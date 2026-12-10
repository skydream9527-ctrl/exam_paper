"""The answer service: drafts, hand-ins, closing, parking, deadlines and link changes."""

import json
import os
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import SplitResult

from files import json_text, links_markdown, set_paper_session, write_atomic
from handler import PAGE_ID, PaperHandler
from links import build_url, fingerprint, new_token, session_token
from model import receipt, validate_answers
from opener import open_answer_page
from session import clear_request, iso, log_event, now, read_request, read_session, update_session

# How often the watcher looks for cancel and revoke requests, the deadline and reminders.
WATCH_INTERVAL = 0.25
# After a receipt could not be written, wait this long before the deadline tries again.
RETRY_DELAY = 5


@dataclass(frozen=True)
class ServeConfig:
    bind: str = "127.0.0.1"
    port: int = 0
    endpoint: Optional[SplitResult] = None
    close_grace: int = 10
    close_action: str = "hand-in"
    deadline: Optional[datetime] = None
    link_ttl: Optional[int] = None
    link_expires_at: Optional[datetime] = None
    remind_every: Optional[int] = None
    remind_max: int = 3
    notify: Optional[str] = None


def load_draft(directory, spec):
    draft = directory / "draft.json"
    if not draft.exists():
        return {}, {}, 0
    saved = json.loads(draft.read_text(encoding="utf-8"))
    if not isinstance(saved, dict) or type(saved.get("revision")) is not int:
        raise ValueError("草稿格式错误，无法恢复。")
    # Drafts saved before notes existed have no notes key.
    notes = saved.get("notes", {})
    validate_answers(spec, saved.get("answers"), notes, final=False)
    return saved["answers"], notes, saved["revision"]


class PaperServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR would let a second process bind a port that is still in use.
    allow_reuse_address = os.name != "nt"

    def __init__(self, directory, spec, config: ServeConfig):
        self.directory, self.spec, self.config = directory, spec, config
        self.form_spec = {key: spec[key] for key in ("title", "context", "next", "questions") if key in spec}
        self.page = (Path(__file__).resolve().parents[1] / "assets/paper.html").read_bytes()
        self.edit_lock = threading.Lock()
        self.stopping = threading.Event()
        self.close_timer = None
        # Open answer pages by page id: whether each is visible and how many presence streams it holds.
        # A new link starts a new generation; streams of the old link no longer count.
        self.pages, self.generation = {}, 0
        self.finished = self.parked = False
        self.deadline, self.link_expires_at = config.deadline, config.link_expires_at
        self.reminders_sent, self.next_reminder = 0, None
        self.retry_at = None
        self.answers, self.notes, self.revision = load_draft(directory, spec)
        self.revoked = frozenset(read_session(directory).get("revoked_links", []))
        token = session_token(directory)
        super().__init__((config.bind, config.port), PaperHandler)
        local_host = f"127.0.0.1:{self.server_port}"
        self.hosts = {local_host}
        self.origins = {f"http://{local_host}"}
        if config.endpoint is not None:
            self.hosts.add(config.endpoint.netloc)
            self.origins.add(f"https://{config.endpoint.netloc}")
        self.use_token(token)

    @property
    def remote(self):
        return self.config.endpoint is not None

    def use_token(self, token):
        prefix = "/" + token + "/"
        prefixes = [prefix]
        endpoint = self.config.endpoint
        if endpoint is not None:
            public_prefix = endpoint.path.rstrip("/") + prefix
            # Forwarders may keep or strip their published path prefix.
            if public_prefix != prefix:
                prefixes.insert(0, public_prefix)
        self.token, self.prefixes = token, prefixes
        self.url = build_url(token, self.server_port, endpoint)

    def link_expired(self):
        return self.link_expires_at is not None and now() >= self.link_expires_at

    def state(self):
        with self.edit_lock:
            return {
                "spec": self.form_spec, "answers": self.answers, "notes": self.notes,
                "revision": self.revision, "submitted": self.finished, "parked": self.parked,
                "close_action": self.config.close_action,
                "deadline": iso(self.deadline) if self.deadline else None,
            }

    def run(self):
        if self.config.remind_every:
            self.next_reminder = now() + timedelta(seconds=self.config.remind_every)
        watcher = threading.Thread(target=self.watch, daemon=True)
        watcher.start()
        try:
            self.serve_forever(poll_interval=0.1)
        finally:
            self.stopping.set()

    # Opening the page

    def any_page_open(self, visible_only=False):
        with self.edit_lock:
            return any(state["streams"] and (state["visible"] or not visible_only) for state in self.pages.values())

    def schedule_open(self, delay):
        """Open the answer page once; after a restart give a page left open time to reconnect."""
        def attempt():
            if delay and self.any_page_open():
                log_event(self.directory, "OPEN_SKIPPED", "已有答题页重新连接，未再打开新页面")
                return
            reason = open_answer_page(self.url)
            if reason is None:
                log_event(self.directory, "PAGE_OPENED")
                print("已在浏览器中打开答题页。", file=sys.stderr, flush=True)
            else:
                log_event(self.directory, "OPEN_FAILED", reason, level="error")
                print(f"未能自动打开答题页（{reason}），请手动打开上面的链接。", file=sys.stderr, flush=True)
        timer = threading.Timer(delay, attempt)
        timer.daemon = True
        timer.start()

    # Answers

    def record(self, data, kind):
        """Handle a draft, submit, leave or park request. Callers hold edit_lock."""
        if not isinstance(data, dict) or type(data.get("revision")) is not int:
            raise ValueError("提交时需要提供整数版本号 revision。")
        if self.finished:
            return 409, {"error": "试卷已经交卷或结束。"}
        answers, notes = data.get("answers"), data.get("notes", {})
        validate_answers(self.spec, answers, notes, final=kind == "submit")
        if kind == "leave":
            # An in-flight draft may already own this revision; keep the newer answers then.
            if data["revision"] == self.revision:
                self.save_draft(answers, notes)
            if self.closes_on_leave():
                self.schedule_close()
            return 200, {"revision": self.revision}
        if data["revision"] != self.revision:
            return 409, {"error": "草稿已在另一页面更新，请刷新后复核。"}
        if kind == "submit":
            self.finish("submitted", answers, notes)
            return 200, {"revision": self.revision}
        self.save_draft(answers, notes)
        if kind == "park":
            self.park()
        return 200, {"revision": self.revision}

    def save_draft(self, answers, notes):
        revision = self.revision + 1
        draft = {"revision": revision, "answers": answers, "notes": notes}
        write_atomic(self.directory / "draft.json", json_text(draft))
        self.revision, self.answers, self.notes = revision, answers, notes

    def finish(self, status, answers, notes, reason=None):
        """Write the final receipt. Callers hold edit_lock; write errors propagate."""
        result = receipt(self.spec, answers, notes, status=status, reason=reason)
        write_atomic(self.directory / "answers.json", json_text(result))
        self.revision, self.answers, self.notes, self.finished = self.revision + 1, answers, notes, True
        self.cancel_close()

    def finish_quietly(self, status, reason=None):
        """Finish with the saved answers. Callers hold edit_lock. Returns whether a receipt was written."""
        if self.finished:
            return False
        try:
            self.finish(status, self.answers, self.notes, reason)
        except (OSError, ValueError) as exc:
            self.retry_at = now() + timedelta(seconds=RETRY_DELAY)
            log_event(self.directory, "RECEIPT_FAILED", str(exc), level="error", status=status)
            print(f"未能写入回执（{status}），继续等待：{exc}", file=sys.stderr, flush=True)
            return False
        threading.Thread(target=self.shutdown, daemon=True).start()
        return True

    def end(self, status, reason=None):
        """Finish without a hand-in from the page (expired or cancelled), then stop serving."""
        with self.edit_lock:
            return self.finish_quietly(status, reason)

    # Leaving, parking and returning

    def closes_on_leave(self):
        return self.config.close_action == "hand-in" and not self.parked

    def park(self):
        """The user saved and stepped away; keep waiting without a close countdown. Callers hold edit_lock."""
        self.parked = True
        self.cancel_close()
        update_session(self.directory, parked_at=iso(now()))
        log_event(self.directory, "PAPER_PARKED", revision=self.revision)

    def page_connected(self, page, visible):
        with self.edit_lock:
            state = self.pages.setdefault(page, {"visible": visible, "streams": 0})
            state["streams"] += 1
            self.cancel_close()
            return self.generation

    def page_disconnected(self, page, generation):
        """A visible page whose stream drops was closed, even if it never sent leave."""
        with self.edit_lock:
            state = self.pages.get(page)
            if state is None or generation != self.generation:
                return
            state["streams"] -= 1
            still_open = any(other["streams"] for other in self.pages.values())
            if state["visible"] and not still_open and not self.finished and self.closes_on_leave():
                self.schedule_close()

    def presence(self, data):
        """Record that a page went to the background or came back."""
        if not isinstance(data, dict) or not isinstance(data.get("page"), str) \
                or not PAGE_ID.fullmatch(data["page"]) or type(data.get("visible")) is not bool:
            raise ValueError("页面状态需要 page 标识和布尔值 visible。")
        with self.edit_lock:
            state = self.pages.setdefault(data["page"], {"visible": data["visible"], "streams": 0})
            state["visible"] = data["visible"]
            if data["visible"]:
                self.cancel_close()
        return 200, {}

    def touch(self):
        """The page was read again: cancel a pending close and end a park."""
        with self.edit_lock:
            self.cancel_close()
            if self.parked and not self.finished:
                self.parked = False
                update_session(self.directory, parked_at=None)
                log_event(self.directory, "PAGE_RETURNED")

    def cancel_close(self):
        if self.close_timer is not None:
            self.close_timer.cancel()
            self.close_timer = None

    def schedule_close(self):
        self.cancel_close()
        timer = threading.Timer(self.config.close_grace, lambda: self.close_after_leave(timer))
        timer.daemon = True
        self.close_timer = timer
        timer.start()

    def close_after_leave(self, timer):
        # One lock hold, so a page that reconnects meanwhile either cancels the timer or comes too late.
        with self.edit_lock:
            # A newer request may have cancelled or replaced this countdown.
            if self.finished or self.close_timer is not timer:
                return
            self.close_timer = None
            self.finish_quietly("closed")

    # Watcher: requests from the CLI, the deadline and reminders

    def watch(self):
        while not self.stopping.wait(WATCH_INTERVAL):
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - keep watching; the failure is logged
                log_event(self.directory, "WATCH_FAILED", repr(exc), level="error")
                print(f"答题服务的后台检查出错：{exc}", file=sys.stderr, flush=True)

    def tick(self):
        if self.finished:
            return
        cancel = read_request(self.directory, "cancel")
        if cancel is not None:
            # The CLI reads the receipt afterwards, so it reports what really happened.
            try:
                if self.end("cancelled", cancel.get("reason")):
                    log_event(self.directory, "PAPER_CANCELLED")
            finally:
                clear_request(self.directory, "cancel")
            return
        if read_request(self.directory, "revoke") is not None:
            try:
                self.rotate_link()
            finally:
                clear_request(self.directory, "revoke")
        waiting_to_retry = self.retry_at is not None and now() < self.retry_at
        if self.deadline is not None and now() >= self.deadline and not waiting_to_retry:
            if self.end("expired"):
                log_event(self.directory, "PAPER_EXPIRED")
            return
        if self.next_reminder is not None and now() >= self.next_reminder:
            self.remind()

    def rotate_link(self):
        """Revoke the current link and serve the paper under a new one."""
        with self.edit_lock:
            if self.finished:
                return
            revoked = self.revoked | {fingerprint(self.token)}
            expires = now() + timedelta(seconds=self.config.link_ttl) if self.config.link_ttl else self.link_expires_at
            # Record the revocation before the new token exists; the current link keeps working until the swap.
            update_session(self.directory, revoked_links=sorted(revoked), link_expires_at=iso(expires) if expires else None)
            token = new_token(self.directory)
            self.revoked, self.link_expires_at = revoked, expires
            self.use_token(token)
            self.pages, self.generation = {}, self.generation + 1
            self.cancel_close()
        if not self.remote:
            try:
                set_paper_session(self.directory, links_markdown(("打开本轮答题页", self.url)))
            except (OSError, UnicodeError) as exc:
                log_event(self.directory, "PAPER_MD_FAILED", str(exc), level="error")
        log_event(self.directory, "LINK_REVOKED")
        print(f"原答题链接已撤销，新链接：\n{self.url}", file=sys.stderr, flush=True)

    def remind(self):
        every = timedelta(seconds=self.config.remind_every)
        self.next_reminder = now() + every
        if self.any_page_open(visible_only=True):
            # The user is on the page right now; a reminder would only interrupt.
            return
        self.reminders_sent += 1
        if self.reminders_sent >= self.config.remind_max:
            self.next_reminder = None
        due = f"，截止 {iso(self.deadline)}" if self.deadline else ""
        print(f"提醒（第 {self.reminders_sent} 次）：试卷仍在等待作答{due}。答题链接：{self.url}",
              file=sys.stderr, flush=True)
        log_event(self.directory, "REMINDER_SENT", count=self.reminders_sent)
        if self.config.notify:
            from notify import run_hook_later
            event = {"type": "paper.reminder", "paper_id": read_session(self.directory).get("paper_id"),
                     "count": self.reminders_sent, "remind_max": self.config.remind_max,
                     "deadline": iso(self.deadline) if self.deadline else None, "parked": self.parked,
                     "url": self.url, "time": iso(now())}
            run_hook_later(self.directory, self.config.notify, event, secret=self.token)
