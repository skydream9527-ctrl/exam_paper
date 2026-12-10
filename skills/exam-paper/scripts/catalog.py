"""Many papers: list their states under a folder, and archive the formal record of a finished one."""

import shutil
from pathlib import Path

from files import json_text, links_markdown, serving_lock, set_paper_session, write_atomic
from lifecycle import status
from session import FINAL_STATUSES, log_event, read_session, update_session

DEFAULT_ROOT = Path(".exam-paper")
MAX_DEPTH = 4
# Only the record of what was asked and decided; never the link token, lock, draft or log.
FORMAL_FILES = ("spec.json", "paper.md", "answers.json", "handoff.md", "event.json")
# The archived session keeps who and when, not how it was served (hook command, port, pid).
ARCHIVED_SESSION_KEYS = ("paper_id", "task_id", "round", "title", "status", "created_at", "updated_at", "deadline")
SUMMARY_KEYS = ("paper_id", "task_id", "title", "status", "serving", "deadline", "next")


def paper_folders(root: Path):
    """Folders holding a spec.json, at most MAX_DEPTH levels below root, in path order."""
    found = []

    def walk(folder, depth):
        if (folder / "spec.json").is_file():
            found.append(folder)
            return
        if depth == MAX_DEPTH:
            return
        for child in sorted(path for path in folder.iterdir() if path.is_dir() and not path.name.startswith(".")):
            walk(child, depth + 1)

    if root.is_dir():
        walk(root, 0)
    return found


def summary(folder: Path) -> dict:
    entry = {"directory": str(folder.resolve()), "round": folder.resolve().name}
    try:
        info = status(folder)
    except (OSError, ValueError) as exc:
        return {**entry, "error": str(exc)}
    session = read_session(folder)
    event = info.get("event") or {}
    return {**entry, **{key: info.get(key) for key in SUMMARY_KEYS}, "updated_at": session.get("updated_at"),
            "acked": bool(event.get("acked_at"))}


def list_papers(root: Path = DEFAULT_ROOT):
    if not root.exists():
        raise ValueError(f"{root} 不存在。试卷默认放在项目根目录的 .exam-paper/<任务>/round-NN 下。")
    return [summary(folder) for folder in paper_folders(root)]


def archive(directory: Path, archive_root: Path) -> Path:
    """Copy the formal record of a finished paper to archive_root/<task_id>/<round>."""
    with serving_lock(directory, "答题服务仍在运行，交卷后再归档。"):
        session = read_session(directory)
        info = status(directory)
        if info["status"] not in FINAL_STATUSES:
            raise ValueError(f"试卷未结束（{info['status']}），交卷、收卷或取消后再归档。")
        task = session.get("task_id") or "untitled"
        target = archive_root / task / directory.resolve().name
        if target.exists() and read_session(target).get("paper_id") != session.get("paper_id"):
            # Another paper already owns this round's name; keep both.
            target = target.with_name(f"{target.name}-{session.get('paper_id')}")
        target.mkdir(parents=True, exist_ok=True)
        for name in FORMAL_FILES:
            if (directory / name).exists():
                shutil.copy2(directory / name, target / name)
        kept = {key: session[key] for key in ARCHIVED_SESSION_KEYS if session.get(key) is not None}
        write_atomic(target / "session.json", json_text(kept))
        if (target / "paper.md").exists():
            # The live paper.md may still hold the answer link if updating it failed at hand-in.
            set_paper_session(target, links_markdown(("查看交卷回执", "answers.json"), ("查看交接材料", "handoff.md")))
        update_session(directory, archived_to=str(target.resolve()))
        log_event(directory, "PAPER_ARCHIVED", target=str(target.resolve()))
    return target.resolve()
