"""Run with python3 -m unittest discover -s tests."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLI = [sys.executable, "-B", str(SKILL / "scripts" / "paper.py")]


class PaperRoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "round"
        self.create = [*CLI, "create", str(FIXTURES / "appointment.json"), "--out", str(self.directory)]
        subprocess.run(self.create, check=True, capture_output=True)
        self.serve = [*CLI, "serve", str(self.directory)]

    def launch(self, *options, expected_url="http://127.0.0.1:"):
        proc = subprocess.Popen([*self.serve, *options], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.addCleanup(self.close, proc)
        # Limit the full test even if the waiter never advertises its URL.
        deadline = threading.Timer(20, proc.kill)
        deadline.start()
        self.addCleanup(deadline.cancel)
        self.url = proc.stderr.readline().strip()
        self.assertTrue(self.url.startswith(expected_url), self.url)
        return proc

    @staticmethod
    def close(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=5)

    @staticmethod
    def request(url, headers=None, body=None):
        req = Request(url, data=body, headers=headers or {})
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def post(self, route, revision, answers):
        data = json.dumps({"revision": revision, "answers": answers}).encode()
        return self.request(self.url + route, {"Content-Type": "application/json"}, data)

    def paper_markdown(self):
        return (self.directory / "paper.md").read_text(encoding="utf-8")

    def test_draft_restart_and_delivery(self):
        proc = self.launch()
        self.assertIn(f"[打开本轮答题页]({self.url})", self.paper_markdown())
        duplicate = subprocess.run(self.serve, check=False, capture_output=True, timeout=5)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertNotEqual(subprocess.run(self.create, check=False, capture_output=True).returncode, 0)

        draft = {"Q1": "public"}
        self.assertEqual(self.post("draft", 0, draft), (200, {"revision": 1}))
        self.assertEqual(self.post("draft", 0, {})[0], 409)
        self.assertEqual(self.post("submit", 1, draft)[0], 400)
        self.assertFalse((self.directory / "answers.json").exists())
        proc.terminate()
        proc.wait(timeout=5)

        resumed = self.launch()
        with urlopen(self.url + "state", timeout=5) as response:
            state = json.load(response)
        self.assertEqual(state["answers"], draft)
        self.assertEqual(state["revision"], 1)
        self.assertFalse(state["submitted"])
        for invalid in (["unknown"], ["created", "created"], "created"):
            self.assertEqual(self.post("submit", 1, {**draft, "Q2": invalid})[0], 400)
        self.assertEqual(self.post("submit", 1, {**draft, "Q2": ["created", "reminder"]})[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual(resumed.returncode, 0, errors)
        receipt = json.loads(output)
        self.assertEqual(receipt, json.loads((self.directory / "answers.json").read_text()))
        self.assertEqual(receipt["decisions"][0]["answer"], "public")
        self.assertEqual(len(receipt["decisions"][1]["answer_labels"]), 2)
        self.assertIsNone(receipt["decisions"][2]["answer"])
        handoff_path = self.directory / "handoff.md"
        handoff = handoff_path.read_text(encoding="utf-8")
        self.assertIn("开发门店预约系统的首版", handoff)
        self.assertIn("向所有顾客开放，用手机号验证身份", handoff)
        self.assertIn("## 待确认的事项\n\n- Q3", handoff)
        self.assertIn("[查看交接材料](handoff.md)", (self.directory / "paper.md").read_text(encoding="utf-8"))
        handoff_path.unlink()
        reread = subprocess.run(self.serve, check=True, capture_output=True, encoding="utf-8", timeout=5)
        self.assertEqual(reread.stdout, output)
        self.assertEqual(handoff_path.read_text(encoding="utf-8"), handoff)

    def test_serving_survives_unwritable_paper_markdown(self):
        paper = self.directory / "paper.md"
        paper.unlink()
        # A directory makes reading or replacing paper.md fail on every platform.
        paper.mkdir()
        proc = self.launch()
        # The warning follows the URL, so the URL stays the first line callers read.
        self.assertIn("答题页照常可用", proc.stderr.readline())
        self.assertEqual(self.post("submit", 0, {"Q1": "public", "Q2": ["created"]})[0], 200)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        self.assertEqual(json.loads(output)["decisions"][0]["answer"], "public")

    def test_record_answers_received_in_chat(self):
        reply = self.directory.parent / "reply.json"
        record = [*CLI, "record", str(self.directory), str(reply)]

        def run_record(answers):
            reply.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")
            return subprocess.run(record, check=False, capture_output=True, encoding="utf-8", timeout=5,
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})

        answers = {"Q1": "member", "Q2": ["reminder"], "Q3": "提前 2 小时内取消，需要人工确认。"}
        # A waiting browser session owns the paper until it stops.
        proc = self.launch()
        busy = run_record(answers)
        self.assertNotEqual(busy.returncode, 0)
        self.assertIn("答题页仍在等待交卷", busy.stderr)
        proc.terminate()
        proc.wait(timeout=5)

        incomplete = run_record({"Q1": "member"})
        self.assertNotEqual(incomplete.returncode, 0)
        self.assertIn("Q2", incomplete.stderr)
        self.assertFalse((self.directory / "answers.json").exists())

        recorded = run_record(answers)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        receipt = json.loads(recorded.stdout)
        self.assertEqual(receipt, json.loads((self.directory / "answers.json").read_text(encoding="utf-8")))
        self.assertEqual(receipt["decisions"][0]["answer_labels"], ["仅限现有会员，使用门店会员身份登录"])
        handoff = (self.directory / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("> 提前 2 小时内取消，需要人工确认。", handoff)
        self.assertIn("[查看交接材料](handoff.md)", self.paper_markdown())

        self.assertNotEqual(run_record(answers).returncode, 0)
        reread = subprocess.run(self.serve, check=True, capture_output=True, encoding="utf-8", timeout=5)
        self.assertEqual(reread.stdout, recorded.stdout)

    def test_forwarded_origin_and_link_survive_restart(self):
        # Simulate an HTTPS forwarder using the headers seen by the backend.
        origin = "https://forms.example.test"
        endpoint = origin + "/agent"
        with socket.socket() as available:
            available.bind(("127.0.0.1", 0))
            port = available.getsockname()[1]
        options = ["--port", str(port), "--public-url", endpoint]
        proc = self.launch(*options, expected_url=endpoint + "/")
        public_link = self.url
        # paper.md is shareable, so it must not carry the link that grants answering.
        token = urlsplit(public_link).path.strip("/").split("/")[-1]
        self.assertNotIn(token, self.paper_markdown())
        self.assertIn("答题链接由 Agent 单独发送", self.paper_markdown())
        upstream = f"http://127.0.0.1:{port}"
        forwarded = upstream + urlsplit(public_link).path
        trimmed = upstream + urlsplit(public_link).path.removeprefix("/agent")
        headers = {"Host": "forms.example.test", "Origin": origin, "Content-Type": "application/json"}
        status, state = self.request(forwarded + "state", headers)
        self.assertEqual(status, 200)
        self.assertNotIn("task", state["spec"])
        self.assertEqual(self.request(trimmed + "state", headers)[0], 200)
        self.assertEqual(self.request(forwarded + "state", {**headers, "Host": "other.example.test"})[0], 404)
        self.assertEqual(self.request(upstream + "/agent/state", headers)[0], 404)
        draft = {"revision": 0, "answers": {"Q1": "public"}}
        draft_body = json.dumps(draft).encode()
        wrong_origin = {**headers, "Origin": "https://other.example.test"}
        self.assertEqual(self.request(forwarded + "draft", wrong_origin, draft_body)[0], 403)
        self.assertEqual(self.request(forwarded + "draft", headers, draft_body), (200, {"revision": 1}))
        proc.terminate()
        proc.wait(timeout=5)

        resumed = self.launch(*options, expected_url=endpoint + "/")
        self.assertEqual(self.url, public_link)
        self.assertEqual(self.request(forwarded + "state", headers)[1]["answers"], draft["answers"])
        answers = {"Q1": "public", "Q2": ["created"], "Q3": "用户在手机交卷。\nAgent 继续开发。"}
        submission = json.dumps({"revision": 1, "answers": answers}).encode()
        self.assertEqual(self.request(trimmed + "submit", headers, submission)[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual(resumed.returncode, 0, errors)
        self.assertEqual(json.loads(output)["decisions"][2]["answer"], answers["Q3"])
        handoff = (self.directory / "handoff.md").read_text(encoding="utf-8")
        self.assertIn("> 用户在手机交卷。\n> Agent 继续开发。", handoff)


if __name__ == "__main__":
    unittest.main()
