"""Paper commands: create, serve or resume, report status, and hand in."""

import dataclasses
import json
import os
import sys
import time
from datetime import timedelta
from pathlib import Path

from files import REMOTE_LINK_NOTE, json_text, links_markdown, lock_busy, serving_lock, set_paper_session, write_atomic
from links import TOKEN_FILE, build_url, fingerprint, https_endpoint, new_token, read_token
from model import STATUSES, answers_from_receipt, check_limits, check_weights, load_spec, receipt
from notify import run_hook
from opener import RECONNECT_WAIT
from render import render_handoff, render_markdown
from server import PaperServer, ServeConfig, load_draft
from session import (
    EVENT_FILE,
    FINAL_STATUSES,
    ack_event,
    clear_request,
    ensure_event,
    iso,
    log_event,
    now,
    parse_time,
    post_request,
    read_json,
    read_session,
    request_path,
    update_session,
)

SERVE_DEFAULTS = {
    "bind": "127.0.0.1", "port": 0, "public_url": None, "close_grace": 10, "close_action": "hand-in",
    "timeout": None, "remind": None, "remind_max": 3, "link_ttl": None, "notify": None,
}
# Runtime files that must never be committed or shared with the paper.
RUNTIME_IGNORE = (TOKEN_FILE, ".remote-token", ".serve.lock", ".request-*", "draft.json", "run.log*")


def ensure_runtime_ignore(directory):
    path = directory / ".gitignore"
    if not path.exists():
        write_atomic(path, "# exam-paper runtime files: answer link, lock, drafts and logs\n"
                     + "\n".join(RUNTIME_IGNORE) + "\n")


def create(spec_path, directory):
    spec = load_spec(spec_path)
    check_limits(spec)
    check_weights(spec)
    markdown = render_markdown(spec)
    directory.mkdir(mode=0o700, parents=True)
    try:
        write_atomic(directory / "paper.md", markdown)
        write_atomic(directory / "spec.json", json_text(spec))
        ensure_runtime_ignore(directory)
        update_session(directory, status="ready", title=spec["title"], task_id=spec.get("task_id"),
                       round=directory.resolve().name)
    except OSError:
        for leftover in directory.iterdir():
            leftover.unlink()
        directory.rmdir()
        raise
    print(directory / "paper.md")


def paper_url(directory, session):
    """The answer link of a paper that is being served, rebuilt from the saved token."""
    token, port = read_token(directory), session.get("port")
    if token is None or port is None:
        return None
    public_url = session.get("options", {}).get("public_url")
    return build_url(token, port, https_endpoint(public_url) if public_url else None)


def busy_message(directory):
    session = read_session(directory)
    url = paper_url(directory, session)
    where = f"答题链接：{url}" if url else "请使用其显示的答题地址。"
    return f"该试卷已有等待进程（PID {session.get('pid', '未知')}）。{where}"


def deliver(directory, spec, notify=None, echo=True):
    """Emit the completion event, refresh the hand-off material and print the receipt.

    The notify hook runs once per new event, also when a restart finds a receipt never delivered.
    """
    raw = (directory / "answers.json").read_bytes()
    try:
        submitted = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f"answers.json 不是有效的回执：{exc}") from exc
    if not isinstance(submitted, dict) or submitted.get("status") not in STATUSES \
            or not isinstance(submitted.get("decisions"), list) or "title" not in submitted:
        raise ValueError("answers.json 格式错误，无法读回回执。")
    session = sync_final_status(directory, submitted["status"])
    event, new = ensure_event(directory, raw, session)
    if new:
        log_event(directory, "PAPER_FINISHED", status=event["status"], event_id=event["event_id"])
    handoff = directory / "handoff.md"
    links = [("查看交卷回执", "answers.json")]
    try:
        write_atomic(handoff, render_handoff(spec, submitted, event["event_id"]))
        links.append(("查看交接材料", "handoff.md"))
        print(f"交接材料：{handoff.resolve()}", file=sys.stderr)
    except (OSError, UnicodeError) as exc:
        log_event(directory, "HANDOFF_FAILED", str(exc), level="error")
        print(f"已交卷，无法写入交接材料：{exc}", file=sys.stderr)
    try:
        set_paper_session(directory, links_markdown(*links))
    except (OSError, UnicodeError) as exc:
        log_event(directory, "PAPER_MD_FAILED", str(exc), level="error")
        print(f"已交卷，无法更新 Markdown 回执链接：{exc}", file=sys.stderr)
    print(f"完成事件：{event['event_id']}（{event['status']}）", file=sys.stderr)
    if not new and event.get("acked_at"):
        print(f"此回执已于 {event['acked_at']} 确认续作。以下是原回执，仅供查阅，不要重复执行后续任务。",
              file=sys.stderr)
    if new and notify:
        run_hook(directory, notify, event)
    if echo:
        print(json_text(submitted), end="")


def ack(directory, event_id=None):
    with serving_lock(directory, "答题服务仍在运行，交卷后再确认完成事件。"):
        event = ack_event(directory, event_id)
    log_event(directory, "EVENT_ACKED", event_id=event["event_id"])
    return event


def sync_final_status(directory, status):
    session = read_session(directory)
    if session.get("status") == status:
        return session
    # The receipt is the record of how the paper ended, so the session follows it.
    return update_session(directory, force=True, status=status, pid=None, parked_at=None)


def resolve_options(given, stored):
    options = {**SERVE_DEFAULTS, **stored, **given}
    if options["bind"] != "127.0.0.1" and options["public_url"] is None:
        raise ValueError("监听非本机地址时须提供 --public-url")
    return options


def expiry(option, given, session, key):
    """An absolute time from a duration given now, or the one kept from an earlier start."""
    if option in given and given[option] is not None:
        return now() + timedelta(seconds=given[option])
    saved = session.get(key)
    return parse_time(saved) if saved else None


def start_server(directory, spec, options, given, session):
    """Bind the service, reusing the previous port so an open page keeps its link."""
    endpoint = https_endpoint(options["public_url"]) if options["public_url"] else None
    config = ServeConfig(
        bind=options["bind"], port=options["port"], endpoint=endpoint, close_grace=options["close_grace"],
        close_action=options["close_action"], deadline=expiry("timeout", given, session, "deadline"),
        link_ttl=options["link_ttl"], link_expires_at=expiry("link_ttl", given, session, "link_expires_at"),
        remind_every=options["remind"], remind_max=options["remind_max"], notify=options["notify"],
    )
    previous = session.get("port")
    if options["port"] or not previous or session.get("bind", "127.0.0.1") != options["bind"]:
        return PaperServer(directory, spec, config), False
    try:
        return PaperServer(directory, spec, dataclasses.replace(config, port=previous)), False
    except OSError:
        return PaperServer(directory, spec, config), True


def announce(directory, server, link_changed):
    """Mirror the session in paper.md, then print the answer URL as the first stderr line."""
    warning = None
    try:
        # Update paper.md first so it is current once the URL is handed over.
        local_link = links_markdown(("打开本轮答题页", server.url))
        set_paper_session(directory, REMOTE_LINK_NOTE if server.remote else local_link)
    except (OSError, UnicodeError) as exc:
        # paper.md may be locked by a viewer on Windows; it only mirrors the link.
        log_event(directory, "PAPER_MD_FAILED", str(exc), level="error")
        warning = f"无法更新 paper.md 的答题链接，答题页照常可用：{exc}"
    print(server.url, file=sys.stderr, flush=True)
    if link_changed:
        print("原答题链接已失效（上次的端口被占用），请改用上面的新链接。", file=sys.stderr, flush=True)
    if warning:
        print(warning, file=sys.stderr, flush=True)


def serve(directory, given, resume=False, open_page=True):
    spec = load_spec(directory / "spec.json")
    with serving_lock(directory, lambda: busy_message(directory), wait=0.5):
        session = read_session(directory)
        if (directory / "answers.json").exists():
            deliver(directory, spec, notify=session.get("options", {}).get("notify"))
            return
        # Holding the lock means no service was running, so leftover requests are stale.
        for action in ("cancel", "revoke"):
            clear_request(directory, action)
        ensure_runtime_ignore(directory)
        options = resolve_options(given, session.get("options", {}) if resume else {})
        try:
            server, link_changed = start_server(directory, spec, options, given, session)
        except (OSError, ValueError) as exc:
            update_session(directory, status="error", pid=None,
                           last_error={"code": "SERVE_FAILED", "message": str(exc), "time": iso(now())})
            log_event(directory, "SERVE_FAILED", str(exc), level="error")
            raise
        with server:
            reconnect = session.get("status") in ("waiting", "stopped", "error") and not link_changed
            config = server.config
            update_session(
                directory, status="waiting", pid=os.getpid(), port=server.server_port,
                bind=options["bind"], options=options, started_at=iso(now()), last_error=None, parked_at=None,
                deadline=iso(config.deadline) if config.deadline else None,
                link_expires_at=iso(config.link_expires_at) if config.link_expires_at else None,
            )
            log_event(directory, "SERVE_RESUMED" if resume else "SERVE_STARTED", port=server.server_port,
                      remote=server.remote, link_changed=link_changed)
            announce(directory, server, link_changed)
            if server.remote:
                print("远程答题：请把链接私发给答题人，本机不自动打开页面。", file=sys.stderr, flush=True)
            elif open_page:
                server.schedule_open(RECONNECT_WAIT if reconnect else 0)
            try:
                server.run()
            except KeyboardInterrupt:
                if not (directory / "answers.json").exists():
                    update_session(directory, status="stopped", pid=None)
                    log_event(directory, "SERVE_STOPPED", "等待被中断，可运行 resume 恢复")
                    raise
            except OSError as exc:
                update_session(directory, status="error", pid=None,
                               last_error={"code": "SERVE_FAILED", "message": str(exc), "time": iso(now())})
                log_event(directory, "SERVE_FAILED", str(exc), level="error")
                raise
        deliver(directory, spec, notify=options["notify"])


def draft_summary(directory, spec):
    try:
        draft = read_json(directory / "draft.json") or {"revision": 0, "answers": {}}
    except (OSError, ValueError) as exc:
        return {"error": f"草稿无法读取：{exc}"}
    answers = draft.get("answers") if isinstance(draft.get("answers"), dict) else {}
    answered = sum(q["weight"] for q in spec["questions"] if answers.get(q["id"]) not in (None, "", []))
    return {"revision": draft.get("revision", 0), "answered": answered,
            "total": sum(q["weight"] for q in spec["questions"])}


NEXT_STEPS = {
    "ready": "运行 serve 发卷",
    "waiting": "等待用户作答，答题链接见 url",
    "stopped": "答题服务未运行，运行 resume 恢复等待（草稿会保留）",
    "error": "答题服务启动失败，按 last_error 处理后运行 resume",
    "cancelled": "试卷已取消，不要按本轮答案继续原任务",
}


def status(directory):
    """Report where the paper stands without changing it."""
    spec = load_spec(directory / "spec.json")
    session = read_session(directory)
    serving = lock_busy(directory)
    receipt_data = read_json(directory / "answers.json")
    event = read_json(directory / EVENT_FILE)
    state = receipt_data["status"] if receipt_data else session.get("status", "ready")
    if state == "waiting" and not serving:
        state = "stopped"
    info = {
        "paper_id": session.get("paper_id"), "task_id": session.get("task_id"), "title": spec["title"],
        "directory": str(directory.resolve()), "status": state, "serving": serving,
    }
    if serving and state == "waiting":
        info["url"] = paper_url(directory, session)
        info["pid"] = session.get("pid")
        info["parked"] = bool(session.get("parked_at"))
    for key in ("deadline", "link_expires_at", "last_error"):
        if session.get(key):
            info[key] = session[key]
    info["draft"] = draft_summary(directory, spec)
    if event is not None:
        info["event"] = {key: event.get(key) for key in ("event_id", "status", "created_at", "acked_at")}
    info["next"] = next_step(state, event, info.get("parked"))
    return info


def next_step(state, event, parked):
    if state in FINAL_STATUSES and state != "cancelled":
        if event is None:
            # Receipts written before completion events existed get one when read back.
            return "运行 resume 读回回执并生成完成事件，再运行 ack 后继续原任务"
        if event.get("acked_at"):
            return "完成事件已确认，无需重复续作"
        return "运行 ack 确认完成事件，再按 answers.json 继续原任务"
    if state == "waiting" and parked:
        return "用户已暂存试卷，稍后会用同一链接回来作答"
    return NEXT_STEPS[state]


REPLY_SHAPE = '回复须写成 {"answers": {题号: 答案}, "notes": {题号: 补充说明}}，notes 可省略。'
COMPLETABLE = ("closed", "expired")


def read_reply(reply_path):
    try:
        reply = json.loads(reply_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{reply_path} 不是有效的 JSON：{exc}") from exc
    if not isinstance(reply, dict) or not isinstance(reply.get("answers"), dict):
        raise ValueError(REPLY_SHAPE)
    notes = reply.get("notes", {})
    if not isinstance(notes, dict):
        raise ValueError(REPLY_SHAPE)
    return reply["answers"], notes


def record(directory, reply_path):
    """Hand in answers collected in chat, or complete a paper that was closed or expired unfinished."""
    spec = load_spec(directory / "spec.json")
    answers, notes = read_reply(reply_path)
    busy = "答题页仍在等待交卷。请先停止该 serve 进程，再记录聊天中的答案。"
    with serving_lock(directory, busy):
        result = directory / "answers.json"
        if result.exists():
            previous = json.loads(result.read_text(encoding="utf-8"))
            state = previous.get("status") if isinstance(previous, dict) else None
            if state == "cancelled":
                raise ValueError("该试卷已取消，不能再记录答案。需要时请重新出卷。")
            if state not in COMPLETABLE:
                raise ValueError("该试卷已交卷，不能重复记录。运行 serve 可读回原回执。")
            # The reply only needs the answers that were missing when the paper ended.
            base_answers, base_notes = answers_from_receipt(previous)
            answers, notes = {**base_answers, **answers}, {**base_notes, **notes}
        write_atomic(result, json_text(receipt(spec, answers, notes)))
        deliver(directory, spec)


SERVICE_REPLY_WAIT = 5


def ask_service(directory, action, payload):
    """Hand a request to the running service and wait until it has been handled."""
    post_request(directory, action, payload)
    end = time.monotonic() + SERVICE_REPLY_WAIT
    while time.monotonic() < end:
        if not request_path(directory, action).exists():
            return
        time.sleep(0.1)
    clear_request(directory, action)
    ensure_open(directory)
    raise ValueError("答题服务没有响应。请稍后重试，或停止该 serve 进程后再执行。")


def ensure_open(directory):
    finished = read_json(directory / "answers.json")
    if finished is not None:
        raise ValueError(f"该试卷已经结束（{finished.get('status')}），不能再执行此操作。")


def cancel(directory, reason=None):
    """End the paper without continuing the task; the draft is kept in the receipt."""
    spec = load_spec(directory / "spec.json")
    ensure_open(directory)
    payload = {"reason": reason} if reason else {}
    if lock_busy(directory):
        ask_service(directory, "cancel", payload)
        result = read_json(directory / "answers.json")
        if result is None:
            raise ValueError("取消没有完成：答题服务未能写入回执，详情见 run.log。")
        if result.get("status") != "cancelled":
            raise ValueError(f"试卷已经结束（{result.get('status')}），没有取消。请按回执处理。")
        return
    with serving_lock(directory, lambda: busy_message(directory)):
        ensure_open(directory)
        try:
            answers, notes, _ = load_draft(directory, spec)
        except (OSError, ValueError) as exc:
            print(f"草稿无法读取，取消回执不含草稿答案：{exc}", file=sys.stderr)
            answers, notes = {}, {}
        write_atomic(directory / "answers.json",
                     json_text(receipt(spec, answers, notes, status="cancelled", reason=reason)))
        log_event(directory, "PAPER_CANCELLED")
        deliver(directory, spec, echo=False)


def revoke(directory):
    """Revoke the answer link and issue a new one. Returns the new URL while the paper is served."""
    load_spec(directory / "spec.json")
    ensure_open(directory)
    if lock_busy(directory):
        before = read_token(directory)
        ask_service(directory, "revoke", {})
        if read_token(directory) == before:
            raise ValueError("答题链接没有撤销成功，详情见 run.log。")
        return paper_url(directory, read_session(directory))
    with serving_lock(directory, lambda: busy_message(directory)):
        session = read_session(directory)
        old = read_token(directory)
        revoked = set(session.get("revoked_links", [])) | ({fingerprint(old)} if old else set())
        new_token(directory)
        ttl = session.get("options", {}).get("link_ttl")
        update_session(directory, revoked_links=sorted(revoked),
                       link_expires_at=iso(now() + timedelta(seconds=ttl)) if ttl else None)
        log_event(directory, "LINK_REVOKED")
    return None


def paper_directory(value):
    path = Path(value)
    if not (path / "spec.json").exists():
        raise ValueError(f"{path} 不是试卷目录（缺少 spec.json）")
    return path
