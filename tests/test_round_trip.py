"""End-to-end tests: run the CLI and talk to the answer service over HTTP."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
EXAMPLE = SKILL / "references" / "example.json"
CLI = [sys.executable, "-B", str(SKILL / "scripts" / "paper.py")]
UTF8 = {**os.environ, "PYTHONIOENCODING": "utf-8"}
REQUIRED = {"cutover": "parallel", "scope": ["posts"]}


class PaperRoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "round"
        self.create = [*CLI, "create", str(EXAMPLE), "--out", str(self.directory)]
        subprocess.run(self.create, check=True, capture_output=True)
        self.serve = [*CLI, "serve", str(self.directory)]
        self.reply = Path(tmp.name) / "reply.json"

    def launch(self, *options, expected_url="http://127.0.0.1:"):
        proc = subprocess.Popen([*self.serve, *options], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", env=UTF8)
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

    def post(self, route, revision, answers, notes=None):
        payload = {"revision": revision, "answers": answers}
        if notes is not None:
            payload["notes"] = notes
        return self.request(self.url + route, {"Content-Type": "application/json"}, json.dumps(payload).encode())

    def record(self, reply):
        self.reply.write_text(json.dumps(reply, ensure_ascii=False), encoding="utf-8")
        return subprocess.run([*CLI, "record", str(self.directory), str(self.reply)], check=False,
                              capture_output=True, encoding="utf-8", timeout=5, env=UTF8)

    def read(self, name):
        return (self.directory / name).read_text(encoding="utf-8")

    def test_draft_restart_and_delivery(self):
        proc = self.launch()
        self.assertIn(f"[打开本轮答题页]({self.url})", self.read("paper.md"))
        duplicate = subprocess.run(self.serve, check=False, capture_output=True, timeout=5)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertNotEqual(subprocess.run(self.create, check=False, capture_output=True).returncode, 0)

        draft, notes = {"cutover": "parallel"}, {"cutover": "并行期间每周同步一次"}
        self.assertEqual(self.post("draft", 0, draft, notes), (200, {"revision": 1}))
        self.assertEqual(self.post("draft", 0, {})[0], 409)
        self.assertEqual(self.post("submit", 1, draft)[0], 400)
        self.assertFalse((self.directory / "answers.json").exists())
        proc.terminate()
        proc.wait(timeout=5)

        resumed = self.launch()
        with urlopen(self.url + "state", timeout=5) as response:
            state = json.load(response)
        self.assertEqual((state["answers"], state["notes"], state["revision"]), (draft, notes, 1))
        self.assertFalse(state["submitted"])
        self.assertEqual(state["spec"]["next"], "Agent 按你的决定搭建新站点并迁移内容")
        for invalid in (["unknown"], ["posts", "posts"], "posts"):
            self.assertEqual(self.post("submit", 1, {**draft, "scope": invalid})[0], 400)
        chosen = {"cutover": "other", "scope": ["posts", "comments"], "budget": "50"}
        self.assertEqual(self.post("submit", 1, chosen)[0], 400)
        self.assertEqual(self.post("submit", 1, {**chosen, "budget": "50\n80"}, {"cutover": "先迁移技术栏目"})[0], 400)
        self.assertEqual(self.post("submit", 1, chosen, {"cutover": "先迁移技术栏目"})[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual(resumed.returncode, 0, errors)
        receipt = json.loads(output)
        self.assertEqual(receipt, json.loads(self.read("answers.json")))
        self.assertEqual((receipt["status"], receipt["score"]), ("submitted", {"total": 100, "answered": 77}))
        cutover, scope, acceptance, budget, _ = receipt["decisions"]
        self.assertEqual((cutover["answer_labels"], cutover["note"]), (["其他"], "先迁移技术栏目"))
        self.assertEqual(len(scope["answer_labels"]), 2)
        self.assertIsNone(acceptance["answer"])
        self.assertEqual((budget["answer"], budget["unit"]), ("50", "元/月"))
        handoff = self.read("handoff.md")
        self.assertIn("把现有的 WordPress 博客迁移到静态站点生成器", handoff)
        self.assertIn("- 其他（见补充说明）", handoff)
        self.assertIn("## 待确认的事项\n\n- acceptance", handoff)
        self.assertIn("[查看交接材料](handoff.md)", self.read("paper.md"))
        (self.directory / "handoff.md").unlink()
        reread = subprocess.run(self.serve, check=True, capture_output=True, encoding="utf-8", timeout=5)
        self.assertEqual(reread.stdout, output)
        self.assertEqual(self.read("handoff.md"), handoff)

    def write_spec(self, name, change):
        spec = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        change(spec)
        path = self.directory.parent / name
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        return path

    def test_create_refuses_scores_that_do_not_rank_the_decisions(self):
        def unranked(spec):
            spec["questions"][0]["weight"] = 20
        path = self.write_spec("unranked.json", unranked)
        target = self.directory.parent / "unranked"
        made = subprocess.run([*CLI, "create", str(path), "--out", str(target)], check=False,
                              capture_output=True, encoding="utf-8", timeout=5, env=UTF8)
        self.assertNotEqual(made.returncode, 0)
        self.assertIn("当前合计 80 分", made.stderr)
        self.assertIn("从高到低", made.stderr)
        self.assertFalse(target.exists())

    def test_papers_made_before_the_score_rules_still_hand_in(self):
        spec = json.loads(self.read("spec.json"))
        spec["questions"][0]["weight"] = 5
        (self.directory / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        recorded = self.record({"answers": REQUIRED})
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        self.assertEqual(json.loads(recorded.stdout)["score"], {"total": 65, "answered": 30})

    def test_leaving_the_page_closes_the_paper(self):
        self.assertNotEqual(subprocess.run([*self.serve, "--close-grace", "0"], check=False,
                                           capture_output=True, timeout=5).returncode, 0)
        proc = self.launch("--close-grace", "1")
        self.assertEqual(self.post("leave", 0, {"cutover": "parallel"}), (200, {"revision": 1}))
        # The closing page's last draft can arrive after leave; it must not keep the paper open.
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 409)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        closed = json.loads(output)
        self.assertEqual((closed["status"], closed["missing"]), ("closed", ["scope"]))
        self.assertEqual(closed["decisions"][0]["answer"], "parallel")
        self.assertIn("用户直接关闭了答题页", self.read("handoff.md"))

        # Required answers collected in chat complete the closed paper.
        busy_free = self.record({"answers": {"scope": ["posts"]}})
        self.assertEqual(busy_free.returncode, 0, busy_free.stderr)
        completed = json.loads(busy_free.stdout)
        self.assertEqual((completed["status"], completed["missing"]), ("submitted", []))
        self.assertEqual(completed["decisions"][0]["answer"], "parallel")
        self.assertIn("用户已提交试卷", self.read("handoff.md"))
        self.assertNotEqual(self.record({"answers": {"acceptance": "抽查 20 篇"}}).returncode, 0)

    def open_presence(self, page, visible):
        parts = urlsplit(self.url)
        sock = socket.create_connection((parts.hostname, parts.port), timeout=5)
        self.addCleanup(sock.close)
        target = f"{parts.path}presence?page={page}&visible={int(visible)}"
        sock.sendall(f"GET {target} HTTP/1.1\r\nHost: {parts.netloc}\r\n\r\n".encode())
        received = b""
        while b": open" not in received:
            chunk = sock.recv(1024)
            self.assertTrue(chunk, received)
            received += chunk
        self.assertIn(b"text/event-stream", received)
        return sock

    def test_a_vanished_visible_page_closes_the_paper(self):
        proc = self.launch("--close-grace", "1")
        self.assertEqual(self.post("draft", 0, {"cutover": "parallel"})[0], 200)
        # A page that went to the background (a phone switching apps) may lose its
        # connection without being closed, so the paper stays open.
        background = self.open_presence("phone", visible=True)
        hidden = json.dumps({"page": "phone", "visible": False}).encode()
        self.assertEqual(self.request(self.url + "presence", {"Content-Type": "application/json"}, hidden)[0], 200)
        background.close()
        time.sleep(2)
        self.assertIsNone(proc.poll())
        # Embedded browsers can destroy a visible tab without firing pagehide;
        # only its dropped connection tells the service the page is gone.
        self.open_presence("pane", visible=True).close()
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        closed = json.loads(output)
        self.assertEqual((closed["status"], closed["decisions"][0]["answer"]), ("closed", "parallel"))

    def test_reopening_within_the_grace_period_keeps_waiting(self):
        proc = self.launch("--close-grace", "1")
        self.assertEqual(self.post("leave", 0, {"cutover": "big_bang"}), (200, {"revision": 1}))
        self.assertEqual(self.request(self.url + "state")[1]["answers"], {"cutover": "big_bang"})
        time.sleep(2)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.directory / "answers.json").exists())

        # A stale leave still starts the countdown but cannot overwrite newer answers.
        self.assertEqual(self.post("leave", 0, {"cutover": "parallel"}), (200, {"revision": 1}))
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        self.assertEqual(json.loads(output)["decisions"][0]["answer"], "big_bang")

    def test_serving_survives_unwritable_paper_markdown(self):
        paper = self.directory / "paper.md"
        paper.unlink()
        # A directory makes reading or replacing paper.md fail on every platform.
        paper.mkdir()
        proc = self.launch()
        # The warning follows the URL, so the URL stays the first line callers read.
        self.assertIn("答题页照常可用", proc.stderr.readline())
        self.assertEqual(self.post("submit", 0, REQUIRED)[0], 200)
        output, errors = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, errors)
        self.assertEqual(json.loads(output)["decisions"][0]["answer"], "parallel")

    def test_record_answers_received_in_chat(self):
        reply = {"answers": {**REQUIRED, "acceptance": "首页和 20 篇文章抽查无误。"},
                 "notes": {"cutover": "并行期间每周同步一次"}}
        # A waiting browser session owns the paper until it stops.
        proc = self.launch()
        busy = self.record(reply)
        self.assertNotEqual(busy.returncode, 0)
        self.assertIn("答题页仍在等待交卷", busy.stderr)
        proc.terminate()
        proc.wait(timeout=5)

        flat = self.record(REQUIRED)
        self.assertNotEqual(flat.returncode, 0)
        self.assertIn('"answers"', flat.stderr)
        incomplete = self.record({"answers": {"cutover": "parallel"}})
        self.assertNotEqual(incomplete.returncode, 0)
        self.assertIn("scope", incomplete.stderr)
        self.assertFalse((self.directory / "answers.json").exists())

        recorded = self.record(reply)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        receipt = json.loads(recorded.stdout)
        self.assertEqual(receipt, json.loads(self.read("answers.json")))
        self.assertEqual(receipt["decisions"][0]["note"], "并行期间每周同步一次")
        self.assertIn("> 首页和 20 篇文章抽查无误。", self.read("handoff.md"))
        self.assertIn("[查看交接材料](handoff.md)", self.read("paper.md"))

        self.assertNotEqual(self.record(reply).returncode, 0)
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
        self.assertNotIn(token, self.read("paper.md"))
        self.assertIn("答题链接由 Agent 单独发送", self.read("paper.md"))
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
        draft = {"revision": 0, "answers": {"cutover": "parallel"}}
        draft_body = json.dumps(draft).encode()
        wrong_origin = {**headers, "Origin": "https://other.example.test"}
        self.assertEqual(self.request(forwarded + "draft", wrong_origin, draft_body)[0], 403)
        self.assertEqual(self.request(forwarded + "draft", headers, draft_body), (200, {"revision": 1}))
        proc.terminate()
        proc.wait(timeout=5)

        resumed = self.launch(*options, expected_url=endpoint + "/")
        self.assertEqual(self.url, public_link)
        self.assertEqual(self.request(forwarded + "state", headers)[1]["answers"], draft["answers"])
        answers = {**REQUIRED, "acceptance": "用户在手机交卷。\nAgent 继续开发。"}
        submission = json.dumps({"revision": 1, "answers": answers}).encode()
        self.assertEqual(self.request(trimmed + "submit", headers, submission)[0], 200)
        output, errors = resumed.communicate(timeout=5)
        self.assertEqual(resumed.returncode, 0, errors)
        self.assertEqual(json.loads(output)["decisions"][2]["answer"], answers["acceptance"])
        self.assertIn("> 用户在手机交卷。\n> Agent 继续开发。", self.read("handoff.md"))


if __name__ == "__main__":
    unittest.main()
