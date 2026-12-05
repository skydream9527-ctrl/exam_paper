#!/usr/bin/env python3
"""Create a Markdown decision paper, wait for its browser submission or record chat answers."""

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
from urllib.parse import urlsplit

from model import load_spec, receipt, render_handoff, render_markdown, validate_answers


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


# paper.md is shareable, so it never carries a link that grants remote answering.
REMOTE_LINK_NOTE = "远程答题链接由 Agent 单独发送。持有完整链接即可作答，请勿公开转发。"


def links_markdown(*links):
    return " · ".join(f"[{label}]({target})" for label, target in links)


def set_paper_session(directory, body):
    """Replace the session block at the end of paper.md with one Markdown line."""
    path = directory / "paper.md"
    content = path.read_bytes().decode("utf-8")
    start = "<!-- exam-paper:session:start -->"
    end = "<!-- exam-paper:session:end -->"
    newline = "\r\n" if "\r\n" in content else "\n"
    block = newline.join((start, body, end))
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
def serving_lock(directory, busy="该试卷已有等待进程，请使用其显示的答题地址。"):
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
            raise ValueError(busy) from exc
        yield


class PaperServer(ThreadingHTTPServer):
    def __init__(self, directory, spec, bind, port, endpoint):
        self.directory = directory
        self.spec = spec
        self.form_spec = {key: spec[key] for key in ("title", "context", "questions")}
        self.page = (Path(__file__).resolve().parents[1] / "assets/paper.html").read_bytes()
        self.prefix = "/" + session_token(directory, endpoint is not None) + "/"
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
        super().__init__((bind, port), PaperHandler)
        local_host = f"127.0.0.1:{self.server_port}"
        local_origin = f"http://{local_host}"
        self.hosts = {local_host}
        self.origins = {local_origin}
        self.prefixes = [self.prefix]
        self.url = local_origin + self.prefix
        if endpoint is not None:
            public_origin = f"https://{endpoint.netloc}"
            public_prefix = endpoint.path.rstrip("/") + self.prefix
            self.hosts.add(endpoint.netloc)
            self.origins.add(public_origin)
            # Forwarders may keep or strip their published path prefix.
            if public_prefix != self.prefix:
                self.prefixes.insert(0, public_prefix)
            self.url = public_origin + public_prefix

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
        if self.headers.get("Host", "").lower() in self.server.hosts:
            for prefix in self.server.prefixes:
                if self.path.startswith(prefix):
                    return self.path[len(prefix):]
        self.respond(404, {"error": "无效的试卷地址。"})
        return None

    def do_GET(self):
        route = self.route()
        if route is None:
            return
        if route == "":
            self.respond(200, self.server.page, "text/html; charset=utf-8")
        elif route == "state":
            with self.server.edit_lock:
                state = {
                    "spec": self.server.form_spec,
                    "answers": self.server.answers,
                    "revision": self.server.revision,
                    "submitted": self.server.submitted,
                }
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
        if origin is not None and origin not in self.server.origins:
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


def https_endpoint(value):
    try:
        endpoint = urlsplit(value)
        if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?", endpoint.netloc):
            raise ValueError
        if endpoint.scheme != "https" or endpoint.port == 0 or re.search(r"[\s?#]", value):
            raise ValueError
        if re.search(r"[^A-Za-z0-9._~/-]|//", endpoint.path) or any(
            part in {".", ".."} for part in endpoint.path.split("/")
        ):
            raise ValueError
    except ValueError as exc:
        raise argparse.ArgumentTypeError("请提供 HTTPS 入口，可带路径前缀，例如 https://papers.example.com/agent。") from exc
    host = endpoint.netloc.lower()
    if endpoint.port == 443:
        host = host.rsplit(":", 1)[0]
    elif endpoint.port is not None:
        host = f'{host.rsplit(":", 1)[0]}:{endpoint.port}'
    return urlsplit(f"https://{host}{endpoint.path}")


def session_token(directory, persistent):
    token = secrets.token_urlsafe(24)
    if not persistent:
        return token
    path = directory / ".remote-token"
    if path.exists():
        saved = path.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{32}", saved):
            raise ValueError("远程答题链接标识无法恢复。")
        return saved
    write_atomic(path, token + "\n")
    return token


def deliver(directory, spec):
    """Refresh the hand-off material from answers.json and print the receipt."""
    submitted = json.loads((directory / "answers.json").read_text(encoding="utf-8"))
    handoff = directory / "handoff.md"
    links = [("查看交卷回执", "answers.json")]
    try:
        write_atomic(handoff, render_handoff(spec, submitted))
        links.append(("查看交接材料", "handoff.md"))
        print(f"交接材料：{handoff.resolve()}", file=sys.stderr)
    except (OSError, UnicodeError) as exc:
        print(f"已交卷，无法写入交接材料：{exc}", file=sys.stderr)
    try:
        set_paper_session(directory, links_markdown(*links))
    except (OSError, UnicodeError) as exc:
        print(f"已交卷，无法更新 Markdown 回执链接：{exc}", file=sys.stderr)
    print(json_text(submitted), end="")


def announce(directory, server, remote):
    """Mirror the session in paper.md, then print the answer URL as the first stderr line."""
    warning = None
    try:
        # Update paper.md first so it is current once the URL is handed over.
        local_link = links_markdown(("打开本轮答题页", server.url))
        set_paper_session(directory, REMOTE_LINK_NOTE if remote else local_link)
    except (OSError, UnicodeError) as exc:
        # paper.md may be locked by a viewer on Windows; it only mirrors the link.
        warning = f"无法更新 paper.md 的答题链接，答题页照常可用：{exc}"
    print(server.url, file=sys.stderr, flush=True)
    if warning:
        print(warning, file=sys.stderr, flush=True)


def serve(directory, bind, port, endpoint):
    spec = load_spec(directory / "spec.json")
    with serving_lock(directory):
        if not (directory / "answers.json").exists():
            with PaperServer(directory, spec, bind, port, endpoint) as server:
                announce(directory, server, remote=endpoint is not None)
                server.serve_forever(poll_interval=0.1)
        deliver(directory, spec)


def record(directory, reply_path):
    """Submit answers collected in chat, producing the same receipt as the answer page."""
    spec = load_spec(directory / "spec.json")
    try:
        answers = json.loads(reply_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{reply_path} 不是有效的 JSON：{exc}") from exc
    busy = "答题页仍在等待交卷。请先停止该 serve 进程，再记录聊天中的答案。"
    with serving_lock(directory, busy):
        if (directory / "answers.json").exists():
            raise ValueError("该试卷已交卷，不能重复记录。运行 serve 可读回原回执。")
        write_atomic(directory / "answers.json", json_text(receipt(spec, answers)))
        deliver(directory, spec)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create", help="生成 Markdown 试卷")
    new.add_argument("spec", type=Path)
    new.add_argument("--out", type=Path, required=True)
    wait = commands.add_parser("serve", help="展示试卷并等待提交")
    wait.add_argument("directory", type=Path)
    wait.add_argument("--public-url", type=https_endpoint, help="转发到本服务的 HTTPS 入口")
    wait.add_argument("--port", type=int, default=0, help="监听端口，默认自动分配")
    wait.add_argument("--bind", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1",
                      help="监听地址，默认仅本机")
    chat = commands.add_parser("record", help="记录在聊天中收到的答案并生成回执")
    chat.add_argument("directory", type=Path)
    chat.add_argument("answers", type=Path, help="以题号为键的 UTF-8 JSON，格式同答题页的 answers")
    args = parser.parse_args()
    if args.command == "serve":
        if not 0 <= args.port <= 65535:
            wait.error("--port 须介于 0 和 65535")
        if args.bind != "127.0.0.1" and args.public_url is None:
            wait.error("监听非本机地址时须提供 --public-url")
    try:
        if args.command == "create":
            create(args.spec, args.out)
        elif args.command == "record":
            record(args.directory, args.answers)
        else:
            serve(args.directory, args.bind, args.port, args.public_url)
    except KeyboardInterrupt:
        print("已停止等待，可再次运行 serve 恢复。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
