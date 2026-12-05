"""File helpers shared by the CLI and the answer service."""

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path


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
