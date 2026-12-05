"""Run with python3 -m unittest discover -s tests."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
CLI = [sys.executable, "-B", str(SKILL / "scripts" / "paper.py")]


class PaperRoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "round"
        self.create = [*CLI, "create", str(SKILL / "references/example.json"), "--out", str(self.directory)]
        subprocess.run(self.create, check=True, capture_output=True)
        self.serve = [*CLI, "serve", str(self.directory)]

    def launch(self):
        proc = subprocess.Popen(self.serve, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.addCleanup(self.close, proc)
        # Limit the full test even if the waiter never advertises its URL.
        deadline = threading.Timer(20, proc.kill)
        deadline.start()
        self.addCleanup(deadline.cancel)
        self.url = proc.stderr.readline().strip()
        self.assertTrue(self.url.startswith("http://127.0.0.1:"), self.url)
        return proc

    @staticmethod
    def close(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=5)

    def post(self, route, revision, answers):
        data = json.dumps({"revision": revision, "answers": answers}).encode()
        req = Request(self.url + route, data=data, headers={"Content-Type": "application/json"})
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_draft_restart_and_delivery(self):
        proc = self.launch()
        duplicate = subprocess.run(self.serve, capture_output=True, timeout=5)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertNotEqual(subprocess.run(self.create, capture_output=True).returncode, 0)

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
        self.assertEqual(subprocess.check_output(self.serve, text=True, timeout=5), output)


if __name__ == "__main__":
    unittest.main()
