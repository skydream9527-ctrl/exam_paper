"""Paper session state: session.json, completion events, the run log and control requests.

Only one process writes a paper directory at a time (see files.serving_lock); the lock
below keeps the service's own threads from interleaving session updates.
"""

import hashlib
import json
import re
import secrets
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from files import json_text, write_atomic

SESSION_FILE = "session.json"
EVENT_FILE = "event.json"
LOG_FILE = "run.log"
LOG_LIMIT = 512 * 1024
FINAL_STATUSES = ("submitted", "closed", "expired", "cancelled")
# Allowed moves between session states. closed and expired can still be completed in chat.
TRANSITIONS = {
    "ready": {"waiting", "submitted", "cancelled", "error"},
    "waiting": {"waiting", "stopped", "error", *FINAL_STATUSES},
    "stopped": {"waiting", "submitted", "cancelled", "error"},
    "error": {"waiting", "stopped", "error", "submitted", "cancelled"},
    "closed": {"submitted"},
    "expired": {"submitted"},
    "submitted": set(),
    "cancelled": set(),
}
DURATION = re.compile(r"([1-9][0-9]*)([smhd]?)")
UNIT_SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}

_session_lock = threading.Lock()


class AlreadyHandled(Exception):
    """The completion event was acknowledged before, or a newer one replaced it."""


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def parse_duration(text: str) -> int:
    """Seconds in a duration such as 45, 45s, 30m, 2h or 1d."""
    match = DURATION.fullmatch(text.strip()) if isinstance(text, str) else None
    if not match:
        raise ValueError(f"无法识别的时长：{text!r}，请写成 45s、30m、2h 或 1d")
    return int(match.group(1)) * UNIT_SECONDS[match.group(2)]


def read_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 格式错误")
    return value


def read_session(directory: Path) -> dict:
    """The stored session, or the state of a paper that was never served."""
    stored = read_json(directory / SESSION_FILE)
    return stored if stored is not None else {"paper_id": None, "status": "ready"}


def check_transition(old: str, new: str) -> None:
    if new not in TRANSITIONS:
        raise ValueError(f"未知的试卷状态：{new}")
    if new != old and new not in TRANSITIONS.get(old, set()):
        raise ValueError(f"试卷状态不能从 {old} 变为 {new}")


def update_session(directory: Path, force: bool = False, **changes) -> dict:
    """Write a new session with the changes applied and return it.

    force skips the transition check; only a receipt, which outranks the session, uses it.
    """
    with _session_lock:
        current = read_session(directory)
        if "status" in changes and not force:
            check_transition(current.get("status", "ready"), changes["status"])
        moment = iso(now())
        updated = {
            **current,
            "paper_id": current.get("paper_id") or "p-" + secrets.token_hex(6),
            "created_at": current.get("created_at") or moment,
            **changes,
            "updated_at": moment,
        }
        write_atomic(directory / SESSION_FILE, json_text(updated))
        return updated


def log_event(directory: Path, code: str, message: str = "", level: str = "info", **fields) -> None:
    """Append one JSON line to run.log. Callers never pass answer links or tokens."""
    entry = {"time": iso(now()), "level": level, "code": code, "message": message, **fields}
    path = directory / LOG_FILE
    try:
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            path.replace(directory / (LOG_FILE + ".1"))
        with path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        # The log is diagnostic only; losing a line must not stop the paper.
        print(f"无法写入运行日志 {path}：{exc}", file=sys.stderr, flush=True)


def ensure_event(directory: Path, raw_receipt: bytes, session: dict) -> "tuple[dict, bool]":
    """Return the completion event for this receipt, creating it when the receipt is new."""
    digest = hashlib.sha256(raw_receipt).hexdigest()
    existing = read_json(directory / EVENT_FILE)
    if existing is not None and existing.get("receipt_sha256") == digest:
        return existing, False
    result = json.loads(raw_receipt.decode("utf-8"))
    root = directory.resolve()
    event = {
        "type": "paper.finished",
        "event_id": "e-" + secrets.token_hex(8),
        "paper_id": session.get("paper_id"),
        "task_id": session.get("task_id"),
        "status": result["status"],
        "title": result["title"],
        "task": result.get("task", result.get("context")),
        "missing": result.get("missing", []),
        "paper_dir": str(root),
        "answers_path": str(root / "answers.json"),
        "handoff_path": str(root / "handoff.md"),
        "created_at": iso(now()),
        "receipt_sha256": digest,
        "acked_at": None,
    }
    write_atomic(directory / EVENT_FILE, json_text(event))
    return event, True


def ack_event(directory: Path, event_id: Optional[str] = None) -> dict:
    """Mark the current completion event as handled exactly once."""
    event = read_json(directory / EVENT_FILE)
    if event is None:
        raise ValueError("这张试卷还没有完成事件，交卷后再确认。")
    if event_id is not None and event_id != event["event_id"]:
        raise AlreadyHandled(f"事件 {event_id} 已被更新的完成事件 {event['event_id']}（{event['status']}）取代，"
                             "请按最新回执处理。")
    if event.get("acked_at"):
        raise AlreadyHandled(f"完成事件 {event['event_id']} 已于 {event['acked_at']} 确认过，不要重复续作。")
    acked = {**event, "acked_at": iso(now())}
    write_atomic(directory / EVENT_FILE, json_text(acked))
    return acked


def request_path(directory: Path, action: str) -> Path:
    return directory / f".request-{action}"


def post_request(directory: Path, action: str, payload: dict) -> None:
    """Ask the running service to act; it polls for these files."""
    write_atomic(request_path(directory, action), json_text(payload))


def read_request(directory: Path, action: str) -> Optional[dict]:
    """A pending request's payload; the service clears it once handled so the CLI can tell."""
    path = request_path(directory, action)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    return payload if isinstance(payload, dict) else {}


def clear_request(directory: Path, action: str) -> None:
    request_path(directory, action).unlink(missing_ok=True)


def take_request(directory: Path, action: str) -> Optional[dict]:
    payload = read_request(directory, action)
    clear_request(directory, action)
    return payload
