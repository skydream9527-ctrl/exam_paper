#!/usr/bin/env python3
"""Create a Markdown decision paper, wait for its browser submission or record chat answers."""

import argparse
import json
import sys
from pathlib import Path

from files import (
    REMOTE_LINK_NOTE,
    json_text,
    links_markdown,
    serving_lock,
    set_paper_session,
    write_atomic,
)
from model import answers_from_receipt, check_weights, load_spec, receipt
from render import render_handoff, render_markdown
from server import PaperServer, https_endpoint


def create(spec_path, directory):
    spec = load_spec(spec_path)
    check_weights(spec)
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


def serve(directory, bind, port, endpoint, close_grace):
    spec = load_spec(directory / "spec.json")
    with serving_lock(directory):
        if not (directory / "answers.json").exists():
            with PaperServer(directory, spec, bind, port, endpoint, close_grace) as server:
                announce(directory, server, remote=endpoint is not None)
                server.serve_forever(poll_interval=0.1)
        deliver(directory, spec)


REPLY_SHAPE = '回复须写成 {"answers": {题号: 答案}, "notes": {题号: 补充说明}}，notes 可省略。'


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
    """Hand in answers collected in chat, or complete a paper that was closed unfinished."""
    spec = load_spec(directory / "spec.json")
    answers, notes = read_reply(reply_path)
    busy = "答题页仍在等待交卷。请先停止该 serve 进程，再记录聊天中的答案。"
    with serving_lock(directory, busy):
        result = directory / "answers.json"
        if result.exists():
            previous = json.loads(result.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or previous.get("status") != "closed":
                raise ValueError("该试卷已交卷，不能重复记录。运行 serve 可读回原回执。")
            # The reply only needs the answers that were missing when the page closed.
            base_answers, base_notes = answers_from_receipt(previous)
            answers, notes = {**base_answers, **answers}, {**base_notes, **notes}
        write_atomic(result, json_text(receipt(spec, answers, notes)))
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
    wait.add_argument("--close-grace", type=int, default=10, metavar="SECONDS",
                      help="页面关闭后等待多少秒仍未重新打开就交卷，默认 10")
    chat = commands.add_parser("record", help="记录在聊天中收到的答案，或补全关闭页面时未答完的试卷")
    chat.add_argument("directory", type=Path)
    chat.add_argument("reply", type=Path, help='UTF-8 JSON：{"answers": {...}, "notes": {...}}')
    args = parser.parse_args()
    if args.command == "serve":
        if not 0 <= args.port <= 65535:
            wait.error("--port 须介于 0 和 65535")
        if args.bind != "127.0.0.1" and args.public_url is None:
            wait.error("监听非本机地址时须提供 --public-url")
        if args.close_grace < 1:
            wait.error("--close-grace 至少为 1 秒")
    try:
        if args.command == "create":
            create(args.spec, args.out)
        elif args.command == "record":
            record(args.directory, args.reply)
        else:
            serve(args.directory, args.bind, args.port, args.public_url, args.close_grace)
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
