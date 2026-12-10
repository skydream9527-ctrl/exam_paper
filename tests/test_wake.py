"""Waking the agent after hand-in: completion events, acknowledgement and the notify hook."""

import json
import os
import shlex
import subprocess
import sys

from support import REQUIRED, PaperCase

HOOK = """import json, os, sys
event = json.load(sys.stdin)
with open(sys.argv[1], "a", encoding="utf-8") as out:
    out.write(json.dumps({"type": os.environ["EXAM_PAPER_EVENT_TYPE"], "dir": os.environ["EXAM_PAPER_DIR"],
                          "event": event}, ensure_ascii=False) + "\\n")
"""


def shell_command(*args):
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


class CompletionEvent(PaperCase):
    def setUp(self):
        super().setUp()
        hook = self.tmp / "hook.py"
        hook.write_text(HOOK, encoding="utf-8")
        self.hook_log = self.tmp / "hook.log"
        self.notify = shell_command(sys.executable, str(hook), str(self.hook_log))

    def hook_calls(self):
        if not self.hook_log.exists():
            return []
        return [json.loads(line) for line in self.hook_log.read_text(encoding="utf-8").splitlines()]

    def submit(self, *options):
        proc = self.launch(*options)
        self.assertEqual(self.post("submit", 0, REQUIRED)[0], 200)
        output, errors = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, errors)
        return output, errors

    def test_hand_in_emits_one_event_that_is_acknowledged_once(self):
        output, errors = self.submit()
        event = self.read_json("event.json")
        self.assertIn(f"完成事件：{event['event_id']}（submitted）", errors)
        self.assertEqual((event["status"], event["paper_id"]), ("submitted", self.status()["paper_id"]))
        self.assertTrue(os.path.isabs(event["handoff_path"]))
        self.assertIn(event["event_id"], self.read("handoff.md"))
        self.assertIn("ack", self.read("handoff.md"))

        first = self.run_cli("ack", str(self.directory))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn(event["event_id"], first.stdout)
        again = self.run_cli("ack", str(self.directory), "--event", event["event_id"])
        self.assertEqual(again.returncode, 3)
        self.assertIn("不要重复续作", again.stderr)

        # Replaying the receipt says it was handled and keeps the same event.
        replay = self.run_cli("resume", str(self.directory), "--no-open")
        self.assertEqual((replay.returncode, replay.stdout), (0, output))
        self.assertIn("不要重复执行后续任务", replay.stderr)
        self.assertEqual(self.read_json("event.json")["event_id"], event["event_id"])
        info = self.status()
        self.assertIsNotNone(info["event"]["acked_at"])
        self.assertIn("无需重复续作", info["next"])

    def test_the_notify_hook_runs_once_with_the_event(self):
        self.submit("--notify", self.notify)
        calls = self.hook_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["type"], "paper.finished")
        self.assertEqual(calls[0]["event"], self.read_json("event.json"))
        self.assertEqual(os.path.realpath(calls[0]["dir"]), os.path.realpath(self.directory))
        replay = self.run_cli("resume", str(self.directory), "--no-open")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(len(self.hook_calls()), 1)

    def test_resume_keeps_the_notify_hook(self):
        proc = self.launch("--notify", self.notify)
        self.stop(proc)
        resumed = self.launch(command="resume")
        self.assertEqual(self.post("submit", 0, REQUIRED)[0], 200)
        resumed.communicate(timeout=10)
        self.assertEqual([call["type"] for call in self.hook_calls()], ["paper.finished"])

    def test_a_failing_hook_does_not_hold_back_the_receipt(self):
        failing = shell_command(sys.executable, "-c", "import sys; sys.exit(4)")
        output, errors = self.submit("--notify", failing)
        self.assertEqual(json.loads(output)["status"], "submitted")
        self.assertIn("通知钩子", errors)
        self.assertIn("NOTIFY_FAILED", self.read("run.log"))

    def test_completing_a_closed_paper_supersedes_its_event(self):
        proc = self.launch("--close-grace", "1")
        self.assertEqual(self.post("leave", 0, {"cutover": "parallel"})[0], 200)
        proc.communicate(timeout=10)
        closed = self.read_json("event.json")
        self.assertEqual((closed["status"], closed["missing"]), ("closed", ["scope"]))
        self.assertEqual(self.record({"answers": {"scope": ["posts"]}}).returncode, 0)
        submitted = self.read_json("event.json")
        self.assertNotEqual(submitted["event_id"], closed["event_id"])
        stale = self.run_cli("ack", str(self.directory), "--event", closed["event_id"])
        self.assertEqual(stale.returncode, 3)
        self.assertIn("取代", stale.stderr)
        self.assertEqual(self.run_cli("ack", str(self.directory)).returncode, 0)

    def test_ack_before_hand_in_is_refused(self):
        early = self.run_cli("ack", str(self.directory))
        self.assertEqual(early.returncode, 1)
        self.assertIn("还没有完成事件", early.stderr)
