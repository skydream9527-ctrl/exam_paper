"""HTTP requests of the answer page: the page itself, its state, presence and answer writes."""

import json
import re
import socket
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs

from files import json_text
from links import mentions_revoked

PAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Forwarders drop idle streams; a comment line every few seconds keeps the presence stream open.
PRESENCE_PING = 15
MAX_BODY = 4 * 1024 * 1024
WRITES = ("draft", "submit", "leave", "park", "presence")
EXPIRED = "答题链接已过期。请回到与 Agent 的聊天，让它重新发送链接；已保存的草稿不会丢失。"
REVOKED = "此答题链接已撤销。请使用 Agent 新发送的链接；已保存的草稿不会丢失。"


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
        """The path after the session prefix, or None once an error was sent."""
        server = self.server
        if self.headers.get("Host", "").lower() in server.hosts:
            for prefix in server.prefixes:
                if self.path.startswith(prefix):
                    if server.link_expired():
                        self.respond(410, {"error": EXPIRED})
                        return None
                    return self.path[len(prefix):]
            if mentions_revoked(self.path.partition("?")[0], server.revoked):
                self.respond(410, {"error": REVOKED})
                return None
        self.respond(404, {"error": "无效的试卷地址。"})
        return None

    def do_GET(self):
        route = self.route()
        if route is None:
            return
        # Opening, reloading or restoring the page reads it again, so it is not closed.
        # A late draft from the closing page is a POST and must not cancel the countdown.
        self.server.touch()
        route, _, query = route.partition("?")
        if route == "":
            self.respond(200, self.server.page, "text/html; charset=utf-8")
        elif route == "presence":
            self.stream_presence(parse_qs(query))
        elif route == "state":
            self.respond(200, self.server.state())
        else:
            self.respond(404, {"error": "找不到该资源。"})

    def stream_presence(self, query):
        page = query.get("page", [""])[0]
        if not PAGE_ID.fullmatch(page):
            self.respond(400, {"error": "缺少页面标识。"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.wfile.write(b"retry: 2000\n: open\n\n")
        self.wfile.flush()
        generation = self.server.page_connected(page, query.get("visible", ["1"])[0] != "0")
        try:
            self.wait_for_disconnect()
        finally:
            self.server.page_disconnected(page, generation)

    def wait_for_disconnect(self):
        self.connection.settimeout(PRESENCE_PING)
        while True:
            try:
                # The page never sends more on this connection; an empty read means it went away.
                if not self.connection.recv(1):
                    return
            except socket.timeout:
                try:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                except OSError:
                    return
            except OSError:
                return

    def read_json_body(self):
        """The request's JSON body, or None once an error was sent."""
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.origins:
            self.respond(403, {"error": "请从本机试卷页面提交。"})
            return None
        if self.headers.get_content_type() != "application/json":
            self.respond(415, {"error": "提交内容需要使用 application/json。"})
            return None
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_BODY:
            self.respond(413, {"error": "请求需要携带有效的正文，最大 4 MiB。"})
            return None
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_POST(self):
        route = self.route()
        if route is None:
            return
        if route not in WRITES:
            self.respond(404, {"error": "找不到该操作。"})
            return
        try:
            data = self.read_json_body()
            if data is None:
                return
            if route == "presence":
                status, result = self.server.presence(data)
            else:
                with self.server.edit_lock:
                    status, result = self.server.record(data, route)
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
