#!/usr/bin/env python3
"""Create a Markdown decision paper or wait for its local browser submission."""

import argparse
import json
import os
import re
import secrets
import sys
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from model import load_spec, receipt, render_markdown, validate_answers


def write_atomic(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary_path = Path(temp.name)
        try:
            temp.write(content.encode("utf-8"))
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            temporary_path.unlink()
            raise
    try:
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def set_paper_link(directory, label, target):
    path = directory / "paper.md"
    content = path.read_bytes().decode("utf-8")
    start = "<!-- exam-paper:session:start -->"
    end = "<!-- exam-paper:session:end -->"
    newline = "\r\n" if "\r\n" in content else "\n"
    block = newline.join((start, f"[{label}]({target})", end))
    pattern = rf"(?ms)^{re.escape(start)}\r?\n.*?^{re.escape(end)}(?=\r?$)"
    updated, replaced = re.subn(pattern, lambda _: block, content, count=1)
    if not replaced:
        spacer = newline if content.endswith("\n") else newline * 2
        updated = content + spacer + block + newline
    if updated != content:
        write_atomic(path, updated)


def create(spec_path, directory):
    spec = load_spec(spec_path)
    markdown = render_markdown(spec)
    directory.mkdir(mode=0o700, parents=True)
    try:
        write_atomic(directory / "paper.md", markdown)
        write_atomic(directory / "spec.json", json_text(spec))
    except OSError:
        (directory / "paper.md").unlink(missing_ok=True)
        directory.rmdir()
        raise
    print(directory / "paper.md")


@contextmanager
def serving_lock(directory):
    # The OS releases this lock even if the waiting agent is killed.
    with (directory / ".serve.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("该试卷已有等待进程，请使用其显示的答题地址。") from exc
        yield


class PaperServer(ThreadingHTTPServer):
    def __init__(self, directory, spec):
        self.directory = directory
        self.spec = spec
        self.page = (Path(__file__).resolve().parents[1] / "assets/paper.html").read_bytes()
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.edit_lock = threading.Lock()
        self.submitted = False
        self.answers = {}
        self.revision = 0
        draft = directory / "draft.json"
        if draft.exists():
            saved = json.loads(draft.read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or type(saved.get("revision")) is not int:
                raise ValueError("草稿格式错误，无法恢复。")
            validate_answers(spec, saved.get("answers"), final=False)
            self.answers, self.revision = saved["answers"], saved["revision"]
        super().__init__(("127.0.0.1", 0), PaperHandler)
        self.host = "127.0.0.1:" + str(self.server_port)

    def record(self, data, final):
        if not isinstance(data, dict) or type(data.get("revision")) is not int:
            raise ValueError("提交时需要提供整数版本号 revision。")
        if self.submitted:
            return 409, {"error": "试卷已经提交。"}
        if data["revision"] != self.revision:
            return 409, {"error": "草稿已在另一页面更新，请刷新后复核。"}
        answers = data.get("answers")
        validate_answers(self.spec, answers, final=final)
        revision = self.revision + 1
        if final:
            write_atomic(self.directory / "answers.json", json_text(receipt(self.spec, answers)))
        else:
            draft = {"revision": revision, "answers": answers}
            write_atomic(self.directory / "draft.json", json_text(draft))
        self.revision, self.answers, self.submitted = revision, answers, final
        return 200, {"revision": revision}


class PaperHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # Keep the session URL out of HTTP access logs.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def respond(self, status, value, mime="application/json; charset=utf-8"):
        body = value if isinstance(value, bytes) else json_text(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def route(self):
        if self.headers.get("Host") != self.server.host or not self.path.startswith(self.server.prefix):
            self.respond(404, {"error": "无效的试卷地址。"})
            return None
        return self.path[len(self.server.prefix):]

    def do_GET(self):
        route = self.route()
        if route is None:
            return
        if route == "":
            self.respond(200, self.server.page, "text/html; charset=utf-8")
        elif route == "state":
            with self.server.edit_lock:
                state = {key: getattr(self.server, key) for key in
                         ("spec", "answers", "revision", "submitted")}
            self.respond(200, state)
        else:
            self.respond(404, {"error": "找不到该资源。"})

    def do_POST(self):
        route = self.route()
        if route is None:
            return
        if route not in ("draft", "submit"):
            self.respond(404, {"error": "找不到该操作。"})
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + self.server.host:
            self.respond(403, {"error": "请从本机试卷页面提交。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.respond(415, {"error": "提交内容需要使用 application/json。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8 * 1024 * 1024:
                self.respond(413, {"error": "请求需要携带有效的正文，最大 8 MiB。"})
                return
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            with self.server.edit_lock:
                status, result = self.server.record(data, route == "submit")
        except (ValueError, RecursionError) as exc:
            self.respond(400, {"error": str(exc)})
            return
        except OSError:
            self.respond(500, {"error": "保存失败，请检查试卷目录的写入权限和可用空间。"})
            return
        try:
            self.respond(status, result)
        finally:
            if status == 200 and route == "submit":
                self.server.shutdown()


def serve(directory):
    spec = load_spec(directory / "spec.json")
    result = directory / "answers.json"
    with serving_lock(directory):
        if not result.exists():
            with PaperServer(directory, spec) as server:
                url = "http://" + server.host + server.prefix
                set_paper_link(directory, "打开本轮答题页", url)
                print(url, file=sys.stderr, flush=True)
                server.serve_forever(poll_interval=0.1)
        try:
            set_paper_link(directory, "查看交卷回执", "answers.json")
        except (OSError, UnicodeError) as exc:
            print(f"已交卷，无法更新 Markdown 回执链接：{exc}", file=sys.stderr)
        print(json_text(json.loads(result.read_text(encoding="utf-8"))), end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create", help="生成 Markdown 试卷")
    new.add_argument("spec", type=Path)
    new.add_argument("--out", type=Path, required=True)
    wait = commands.add_parser("serve", help="展示本地试卷并等待提交")
    wait.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            create(args.spec, args.out)
        else:
            serve(args.directory)
    except KeyboardInterrupt:
        print("已停止等待，可再次运行 serve 恢复。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
