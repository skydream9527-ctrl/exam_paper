"""Regressions found in review: races with the service, hook safety, archives and installs."""

import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import REQUIRED, SKILL, PaperCase

sys.path.insert(0, str(SKILL / "scripts"))

import lifecycle  # noqa: E402
import notify  # noqa: E402
from files import json_text, serving_lock  # noqa: E402
from model import load_spec, receipt  # noqa: E402
from session import request_path  # noqa: E402


class ServiceRaces(PaperCase):
    def test_cancel_reports_a_paper_that_was_submitted_meanwhile(self):
        spec = load_spec(self.directory / "spec.json")
        held, done = threading.Event(), threading.Event()

        def service():
            # Stand in for a service that hands in just as the cancel request arrives.
            with serving_lock(self.directory):
                held.set()
                path = request_path(self.directory, "cancel")
                while not path.exists():
                    time.sleep(0.02)
                (self.directory / "answers.json").write_text(json_text(receipt(spec, REQUIRED, {})), "utf-8")
                path.unlink()
                done.wait(5)

        worker = threading.Thread(target=service)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(done.set)
        held.wait(5)
        with self.assertRaises(ValueError) as caught:
            lifecycle.cancel(self.directory)
        self.assertIn("submitted", str(caught.exception))

    def test_a_stale_cancel_request_does_not_end_the_next_start(self):
        (self.directory / ".request-cancel").write_text("{}", encoding="utf-8")
        proc = self.launch()
        time.sleep(1)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.directory / ".request-cancel").exists())

    def test_a_malformed_receipt_is_reported_without_a_traceback(self):
        (self.directory / "answers.json").write_text("{}", encoding="utf-8")
        resumed = self.run_cli("resume", str(self.directory), "--no-open")
        self.assertEqual(resumed.returncode, 1)
        self.assertIn("answers.json", resumed.stderr)
        self.assertNotIn("Traceback", resumed.stderr)


class HookSafety(unittest.TestCase):
    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.event = {"type": "paper.reminder"}

    def test_a_hanging_hook_with_children_is_stopped(self):
        child = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"
        command = subprocess.list2cmdline([sys.executable, "-c", child])
        started = time.monotonic()
        with mock.patch.object(notify, "HOOK_TIMEOUT", 1):
            self.assertFalse(notify.run_hook(self.directory, command, self.event))
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("NOTIFY_FAILED", (self.directory / "run.log").read_text("utf-8"))

    def test_the_token_is_redacted_before_truncation(self):
        token = "T" * 16 + "U" * 16
        script = f"import sys; sys.stderr.write('{token}' + 'x' * 290); sys.exit(1)"
        command = subprocess.list2cmdline([sys.executable, "-c", script])
        self.assertFalse(notify.run_hook(self.directory, command, self.event, secret=token))
        log = (self.directory / "run.log").read_text("utf-8")
        self.assertNotIn("UUUU", log)
        self.assertNotIn("TTTT", log)


class ArchiveHygiene(PaperCase):
    def test_the_archive_holds_no_hook_command_or_link(self):
        proc = self.launch("--notify", "echo secret-hook")
        token = self.url.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(self.post("submit", 0, REQUIRED)[0], 200)
        proc.communicate(timeout=10)
        archived = Path(self.run_cli("archive", str(self.directory), "--to", str(self.tmp / "archive")).stdout.strip())
        session = (archived / "session.json").read_text("utf-8")
        self.assertNotIn("secret-hook", session)
        self.assertNotIn('"pid"', session)
        for name in ("paper.md", "session.json", "event.json", "handoff.md"):
            self.assertNotIn(token, (archived / name).read_text("utf-8"))


class InstallSafety(unittest.TestCase):
    def test_install_only_targets_an_exam_paper_folder(self):
        import tempfile
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            skills = Path(tmp) / "skills"
            (skills / "other-skill").mkdir(parents=True)
            done = subprocess.run([sys.executable, "-B", str(root / "tools" / "package_skill.py"), "install",
                                   str(skills), "--force"], capture_output=True, encoding="utf-8", check=False)
            self.assertEqual(done.returncode, 1)
            self.assertIn("exam-paper", done.stderr)
            self.assertTrue((skills / "other-skill").is_dir())
