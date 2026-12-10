"""Unit tests for paper sessions: state transitions, completion events, logs and control requests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
sys.path.insert(0, str(SKILL / "scripts"))

from files import lock_busy, serving_lock  # noqa: E402
from session import (  # noqa: E402
    AlreadyHandled,
    ack_event,
    ensure_event,
    log_event,
    parse_duration,
    post_request,
    read_session,
    take_request,
    update_session,
)


class SessionCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)


class SessionState(SessionCase):
    def test_a_paper_without_a_session_reads_as_ready(self):
        self.assertEqual(read_session(self.directory)["status"], "ready")
        self.assertIsNone(read_session(self.directory)["paper_id"])

    def test_the_first_update_assigns_a_stable_paper_id(self):
        first = update_session(self.directory, status="waiting", pid=42)
        self.assertRegex(first["paper_id"], r"^p-[0-9a-f]{12}$")
        again = update_session(self.directory, status="stopped")
        self.assertEqual(again["paper_id"], first["paper_id"])
        self.assertEqual(again["pid"], 42)
        self.assertEqual(json.loads((self.directory / "session.json").read_text("utf-8")), again)

    def test_updates_return_new_dicts(self):
        before = update_session(self.directory, status="waiting")
        after = update_session(self.directory, parked_at="2026-12-09T10:00:00Z")
        self.assertNotIn("parked_at", before)
        self.assertEqual(after["status"], "waiting")

    def test_allowed_transitions(self):
        paths = [
            ["waiting", "submitted"],
            ["waiting", "closed", "submitted"],
            ["waiting", "expired", "submitted"],
            ["waiting", "stopped", "waiting", "cancelled"],
            ["waiting", "error", "waiting", "submitted"],
            ["submitted"],
            ["cancelled"],
        ]
        for path in paths:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                for status in path:
                    update_session(Path(tmp), status=status)

    def test_final_states_do_not_reopen(self):
        cases = {"submitted": "waiting", "cancelled": "submitted", "closed": "waiting", "expired": "cancelled"}
        for final, follow in cases.items():
            with self.subTest(final=final), tempfile.TemporaryDirectory() as tmp:
                update_session(Path(tmp), status="waiting")
                update_session(Path(tmp), status=final)
                with self.assertRaises(ValueError) as caught:
                    update_session(Path(tmp), status=follow)
                self.assertIn(final, str(caught.exception))

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(ValueError):
            update_session(self.directory, status="parked")


class CompletionEvents(SessionCase):
    def write_receipt(self, status="submitted", answer="parallel"):
        receipt = {"status": status, "title": "卷", "task": "原任务", "context": "背景", "missing": [],
                   "decisions": [{"id": "cutover", "answer": answer}]}
        raw = json.dumps(receipt, ensure_ascii=False).encode("utf-8")
        (self.directory / "answers.json").write_bytes(raw)
        return raw

    def test_a_receipt_produces_one_event(self):
        session = update_session(self.directory, status="submitted", task_id="blog")
        event, fresh = ensure_event(self.directory, self.write_receipt(), session)
        self.assertTrue(fresh)
        self.assertRegex(event["event_id"], r"^e-[0-9a-f]{16}$")
        for key in ("paper_id", "status", "answers_path", "handoff_path", "task", "event_id", "created_at"):
            self.assertIn(key, event)
        self.assertEqual((event["paper_id"], event["task_id"]), (session["paper_id"], "blog"))
        self.assertEqual((event["status"], event["task"]), ("submitted", "原任务"))
        self.assertTrue(Path(event["answers_path"]).is_absolute())
        again, fresh = ensure_event(self.directory, self.write_receipt(), session)
        self.assertFalse(fresh)
        self.assertEqual(again["event_id"], event["event_id"])

    def test_a_changed_receipt_produces_a_new_event(self):
        session = update_session(self.directory, status="waiting")
        closed, _ = ensure_event(self.directory, self.write_receipt("closed"), session)
        submitted, fresh = ensure_event(self.directory, self.write_receipt("submitted"), session)
        self.assertTrue(fresh)
        self.assertNotEqual(closed["event_id"], submitted["event_id"])

    def test_ack_is_idempotent(self):
        session = update_session(self.directory, status="submitted")
        event, _ = ensure_event(self.directory, self.write_receipt(), session)
        acked = ack_event(self.directory)
        self.assertEqual(acked["event_id"], event["event_id"])
        self.assertIsNotNone(acked["acked_at"])
        with self.assertRaises(AlreadyHandled) as caught:
            ack_event(self.directory, event["event_id"])
        self.assertIn("不要重复续作", str(caught.exception))
        # A replayed receipt keeps the acknowledgement.
        replayed, fresh = ensure_event(self.directory, self.write_receipt(), session)
        self.assertFalse(fresh)
        self.assertEqual(replayed["acked_at"], acked["acked_at"])

    def test_ack_of_a_superseded_event(self):
        session = update_session(self.directory, status="waiting")
        old, _ = ensure_event(self.directory, self.write_receipt("closed"), session)
        ensure_event(self.directory, self.write_receipt("submitted"), session)
        with self.assertRaises(AlreadyHandled) as caught:
            ack_event(self.directory, old["event_id"])
        self.assertIn("取代", str(caught.exception))

    def test_ack_without_an_event(self):
        with self.assertRaises(ValueError):
            ack_event(self.directory)


class RunLog(SessionCase):
    def test_log_lines_are_json(self):
        log_event(self.directory, "OPEN_FAILED", "没有可用的浏览器", level="error", port=8765)
        log_event(self.directory, "SERVE_STARTED")
        lines = (self.directory / "run.log").read_text("utf-8").splitlines()
        first = json.loads(lines[0])
        self.assertEqual((first["level"], first["code"], first["port"]), ("error", "OPEN_FAILED", 8765))
        self.assertEqual(json.loads(lines[1])["level"], "info")

    def test_a_large_log_rotates(self):
        log = self.directory / "run.log"
        log.write_text("x" * (600 * 1024), encoding="utf-8")
        log_event(self.directory, "SERVE_STARTED")
        self.assertTrue((self.directory / "run.log.1").exists())
        self.assertEqual(len(log.read_text("utf-8").splitlines()), 1)


class ControlRequests(SessionCase):
    def test_a_request_is_taken_once(self):
        self.assertIsNone(take_request(self.directory, "cancel"))
        post_request(self.directory, "cancel", {"reason": "需求变了"})
        self.assertEqual(take_request(self.directory, "cancel"), {"reason": "需求变了"})
        self.assertIsNone(take_request(self.directory, "cancel"))


class Durations(unittest.TestCase):
    def test_units(self):
        self.assertEqual([parse_duration(v) for v in ("45", "45s", "30m", "2h", "1d")], [45, 45, 1800, 7200, 86400])

    def test_rejects_bad_values(self):
        for value in ("", "0", "-5m", "1w", "1.5h", "h"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_duration(value)


class LockProbe(SessionCase):
    def test_probe_sees_a_held_lock(self):
        self.assertFalse(lock_busy(self.directory))
        with serving_lock(self.directory):
            self.assertTrue(lock_busy(self.directory))
        self.assertFalse(lock_busy(self.directory))


if __name__ == "__main__":
    unittest.main()
