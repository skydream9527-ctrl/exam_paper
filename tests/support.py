"""Shared helpers for tests that run the CLI and talk to the answer service over HTTP."""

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


class PaperCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.directory = self.tmp / "round"
        self.create = [*CLI, "create", str(EXAMPLE), "--out", str(self.directory)]
        subprocess.run(self.create, check=True, capture_output=True)
        self.serve = [*CLI, "serve", str(self.directory)]
        self.reply = self.tmp / "reply.json"

    def launch(self, *options, expected_url="http://127.0.0.1:", command="serve", env=None, open_page=False):
        """Start serve or resume in the background and read the answer URL from its first stderr line."""
        args = [*CLI, command, str(self.directory), *options]
        if not open_page:
            args.append("--no-open")
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                encoding="utf-8", env=env or UTF8)
        self.addCleanup(self.close, proc)
        # Limit the full test even if the waiter never advertises its URL.
        deadline = threading.Timer(30, proc.kill)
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
    def stop(proc):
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

    def run_cli(self, *args, timeout=10):
        return subprocess.run([*CLI, *args], check=False, capture_output=True, encoding="utf-8",
                              timeout=timeout, env=UTF8)

    def record(self, reply):
        self.reply.write_text(json.dumps(reply, ensure_ascii=False), encoding="utf-8")
        return self.run_cli("record", str(self.directory), str(self.reply))

    def status(self):
        result = self.run_cli("status", str(self.directory))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def read(self, name):
        return (self.directory / name).read_text(encoding="utf-8")

    def read_json(self, name):
        return json.loads(self.read(name))

    def open_presence(self, page, visible=True, url=None):
        parts = urlsplit(url or self.url)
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

    @staticmethod
    def wait_until(condition, timeout=8, interval=0.05):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(interval)
        return condition()
