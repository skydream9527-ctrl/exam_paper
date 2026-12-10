"""Run the host's notify hook with a paper event on standard input."""

import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Optional

from files import json_text
from session import log_event

HOOK_TIMEOUT = 30
DETAIL_LIMIT = 300


def stop_tree(proc: subprocess.Popen) -> None:
    """Stop the shell and anything it started, so no child keeps the service waiting."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.kill()
    proc.wait()


def run_hook(directory: Path, command: str, event: dict, secret: Optional[str] = None) -> bool:
    """Run command in a shell with the event as JSON on stdin. Failures are reported, never raised.

    The command comes from the agent's own serve options, so it runs with the agent's permissions.
    Output goes to a file rather than a pipe: a child left running cannot hold the service on a pipe.
    """
    env = {**os.environ, "EXAM_PAPER_EVENT_TYPE": event["type"], "EXAM_PAPER_DIR": str(directory.resolve())}
    with tempfile.TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(command, shell=True, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=errors, env=env, start_new_session=os.name != "nt")
        except OSError as exc:
            return report_failure(directory, event, str(exc), secret)
        try:
            proc.communicate(json_text(event).encode("utf-8"), timeout=HOOK_TIMEOUT)
        except subprocess.TimeoutExpired:
            stop_tree(proc)
            return report_failure(directory, event, f"超过 {HOOK_TIMEOUT} 秒仍未结束，已停止", secret)
        if proc.returncode != 0:
            errors.seek(0)
            detail = errors.read().decode("utf-8", "replace").strip()
            return report_failure(directory, event, f"退出码 {proc.returncode}：{detail}", secret)
    log_event(directory, "NOTIFY_SENT", event_type=event["type"])
    return True


def report_failure(directory, event, detail, secret):
    # Redact before shortening, so a cut can never leave part of the token behind.
    if secret:
        detail = detail.replace(secret, "***")
    detail = detail[-DETAIL_LIMIT:]
    log_event(directory, "NOTIFY_FAILED", detail, level="error", event_type=event["type"])
    print(f"通知钩子执行失败（{event['type']}）：{detail}", file=sys.stderr, flush=True)
    return False


def run_hook_later(directory: Path, command: str, event: dict, secret: Optional[str] = None) -> None:
    """Notify without holding up the answer service."""
    threading.Thread(target=run_hook, args=(directory, command, event, secret), daemon=True).start()
