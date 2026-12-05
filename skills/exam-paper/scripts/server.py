"""HTTP service that shows the answer page and records drafts and hand-ins."""

import argparse
import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from files import json_text, write_atomic
from model import receipt, validate_answers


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
            validate_answers(spec, saved.get("answers"), {}, final=False)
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
        validate_answers(self.spec, answers, {}, final=final)
        revision = self.revision + 1
        if final:
            write_atomic(self.directory / "answers.json", json_text(receipt(self.spec, answers, {})))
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
