"""Session lifecycle: status, resume after interruption, and opening the answer page."""

import json
import os
import signal
import socket
import sys
import time
import unittest
from unittest import mock
from urllib.parse import urlsplit

from support import REQUIRED, SKILL, UTF8, PaperCase

sys.path.insert(0, str(SKILL / "scripts"))

import opener  # noqa: E402

FAKE_BROWSER = """#!{python}
import os, sys
with open(os.environ["FAKE_BROWSER_LOG"], "a", encoding="utf-8") as log:
    log.write(sys.argv[1] + "\\n")
sys.exit(int(os.environ.get("FAKE_BROWSER_EXIT", "0")))
"""


class StatusAndResume(PaperCase):
    def test_a_new_paper_is_ready(self):
        info = self.status()
        self.assertEqual(info["status"], "ready")
        self.assertRegex(info["paper_id"], r"^p-[0-9a-f]{12}$")
        self.assertEqual(info["title"], "博客迁移到静态站点 · 开工确认卷")
        self.assertFalse(info["serving"])
        self.assertIn("serve", info["next"])

    def test_resume_keeps_the_link_and_the_draft(self):
        proc = self.launch()
        first_url = self.url
        info = self.status()
        self.assertEqual((info["status"], info["serving"], info["url"]), ("waiting", True, first_url))
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"}), (200, {"revision": 1}))
        self.stop(proc)

        stopped = self.status()
        self.assertEqual((stopped["status"], stopped["serving"]), ("stopped", False))
        self.assertNotIn("url", stopped)
        self.assertIn("resume", stopped["next"])
        self.assertEqual(stopped["draft"]["revision"], 1)

        resumed = self.launch(command="resume")
        # The token and the port survive, so a page left open keeps working.
        self.assertEqual(self.url, first_url)
        state = self.request(self.url + "state")[1]
        self.assertEqual((state["answers"], state["revision"]), ({"cutover": "parallel"}, 1))
        self.assertEqual(self.post("submit", 1, REQUIRED)[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual(resumed.returncode, 0, errors)
        self.assertEqual(json.loads(output)["status"], "submitted")
        self.assertEqual(self.status()["status"], "submitted")

    def test_a_second_service_names_the_running_link(self):
        self.launch()
        for command in ("serve", "resume"):
            second = self.run_cli(command, str(self.directory), "--no-open")
            self.assertNotEqual(second.returncode, 0)
            self.assertIn(self.url, second.stderr)

    def test_resume_reports_a_changed_link_when_the_port_is_taken(self):
        proc = self.launch()
        old_url = self.url
        self.stop(proc)
        blocker = socket.socket()
        self.addCleanup(blocker.close)
        blocker.bind(("127.0.0.1", urlsplit(old_url).port))
        blocker.listen()
        resumed = self.launch(command="resume")
        self.assertNotEqual(self.url, old_url)
        self.assertIn("原答题链接已失效", resumed.stderr.readline())
        self.assertEqual(self.status()["url"], self.url)

    def test_the_session_never_stores_the_link(self):
        proc = self.launch()
        session = self.read_json("session.json")
        self.assertEqual((session["status"], session["port"]), ("waiting", urlsplit(self.url).port))
        self.assertEqual(session["pid"], proc.pid)
        token = urlsplit(self.url).path.strip("/")
        self.assertNotIn(token, self.read("session.json"))
        self.assertNotIn(token, self.read("run.log"))
        self.assertIn(".session-token", self.read(".gitignore"))

    @unittest.skipIf(os.name == "nt", "SIGTERM cannot be caught on Windows")
    def test_termination_is_recorded_as_stopped(self):
        proc = self.launch()
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=5)
        self.assertEqual(self.read_json("session.json")["status"], "stopped")
        self.assertIn("SERVE_STOPPED", self.read("run.log"))

    def test_a_broken_draft_is_reported_as_an_error_until_resumed(self):
        (self.directory / "draft.json").write_text("[]", encoding="utf-8")
        failed = self.run_cli("serve", str(self.directory), "--no-open")
        self.assertEqual(failed.returncode, 1)
        info = self.status()
        self.assertEqual(info["status"], "error")
        self.assertEqual(info["last_error"]["code"], "SERVE_FAILED")
        self.assertIn("草稿", info["last_error"]["message"])
        (self.directory / "draft.json").unlink()
        self.launch(command="resume")
        self.assertEqual(self.status()["status"], "waiting")

    def test_resume_on_a_finished_paper_reads_the_receipt(self):
        recorded = self.record({"answers": REQUIRED})
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        resumed = self.run_cli("resume", str(self.directory), "--no-open")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(resumed.stdout, recorded.stdout)


class OpenAnswerPage(unittest.TestCase):
    URL = "http://127.0.0.1:9/token/"

    def test_success(self):
        calls = []
        self.assertIsNone(opener.open_answer_page(self.URL, lambda url, new: calls.append(url) or True))
        self.assertEqual(calls, [self.URL])

    def test_failures_are_reported_not_raised(self):
        def broken(url, new):
            raise OSError("无法启动")
        self.assertIn("无法启动", opener.open_answer_page(self.URL, broken))
        self.assertIn("浏览器", opener.open_answer_page(self.URL, lambda url, new: False))

    def test_headless_linux_is_not_attempted(self):
        calls = []
        with mock.patch.object(opener.sys, "platform", "linux"), mock.patch.dict(os.environ, clear=True):
            reason = opener.open_answer_page(self.URL, lambda url, new: calls.append(url) or True)
        self.assertIn("图形界面", reason)
        self.assertEqual(calls, [])


@unittest.skipIf(os.name == "nt", "the fake browser is a POSIX script")
class AutomaticOpening(PaperCase):
    def setUp(self):
        super().setUp()
        browser = self.tmp / "fake-browser"
        browser.write_text(FAKE_BROWSER.format(python=sys.executable), encoding="utf-8")
        browser.chmod(0o755)
        self.opened = self.tmp / "opened.log"
        self.env = {**UTF8, "BROWSER": str(browser), "FAKE_BROWSER_LOG": str(self.opened)}

    def opened_urls(self):
        return self.opened.read_text(encoding="utf-8").splitlines() if self.opened.exists() else []

    def test_serve_opens_the_page_once(self):
        proc = self.launch(env=self.env, open_page=True)
        self.assertTrue(self.wait_until(lambda: self.opened_urls() == [self.url]), self.opened_urls())
        self.assertIn("已在浏览器中打开答题页", proc.stderr.readline())
        time.sleep(0.5)
        self.assertEqual(self.opened_urls(), [self.url])

    def test_no_open_leaves_the_browser_alone(self):
        self.launch(env=self.env)
        time.sleep(1.5)
        self.assertEqual(self.opened_urls(), [])

    def test_a_failing_browser_does_not_stop_the_service(self):
        proc = self.launch(env={**self.env, "FAKE_BROWSER_EXIT": "1"}, open_page=True)
        self.assertIn("未能自动打开答题页", proc.stderr.readline())
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        self.assertIn("OPEN_FAILED", self.read("run.log"))

    def test_remote_papers_are_not_opened_here(self):
        with socket.socket() as available:
            available.bind(("127.0.0.1", 0))
            port = available.getsockname()[1]
        proc = self.launch("--port", str(port), "--public-url", "https://forms.example.test/agent",
                           expected_url="https://forms.example.test/agent/", env=self.env, open_page=True)
        self.assertIn("远程答题", proc.stderr.readline())
        time.sleep(1)
        self.assertEqual(self.opened_urls(), [])

    def test_resume_waits_for_an_open_page_before_opening_another(self):
        proc = self.launch(env=self.env, open_page=True)
        self.assertTrue(self.wait_until(lambda: len(self.opened_urls()) == 1))
        self.stop(proc)
        # The page left open reconnects its presence stream within the retry interval.
        resumed = self.launch(command="resume", env=self.env, open_page=True)
        self.open_presence("left-open")
        time.sleep(opener.RECONNECT_WAIT + 1)
        self.assertEqual(len(self.opened_urls()), 1)
        self.stop(resumed)
        # Without a page to reconnect, resume opens one.
        self.launch(command="resume", env=self.env, open_page=True)
        self.assertTrue(self.wait_until(lambda: len(self.opened_urls()) == 2, timeout=opener.RECONNECT_WAIT + 4))


if __name__ == "__main__":
    unittest.main()
