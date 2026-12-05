#!/usr/bin/env python3
"""Create a Markdown decision paper, wait for its browser submission or record chat answers."""

import argparse
import json
import sys
from pathlib import Path

from files import REMOTE_LINK_NOTE, json_text, links_markdown, serving_lock, set_paper_session, write_atomic
from model import load_spec, receipt
from render import render_handoff, render_markdown
from server import PaperServer, https_endpoint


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
        write_atomic(directory / "answers.json", json_text(receipt(spec, answers, {})))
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
