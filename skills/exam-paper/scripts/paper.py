#!/usr/bin/env python3
"""Create a Markdown decision paper, wait for its browser submission or record chat answers."""

import argparse
import signal
import sys
from pathlib import Path

import catalog
import lifecycle
from files import json_text
from links import https_endpoint
from session import AlreadyHandled, parse_duration

# Exit code for a completion event that was already handled; the agent must not continue twice.
EXIT_HANDLED = 3


def duration(value):
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def public_url(value):
    https_endpoint(value)
    return value


def add_serve_options(command):
    # Defaults stay None so resume can tell given options from the ones it restores.
    command.add_argument("directory", type=Path)
    command.add_argument("--no-open", action="store_true",
                         help="不自动打开浏览器：宿主有内置面板、无界面环境或自动化测试时使用")
    command.add_argument("--public-url", type=public_url, help="转发到本服务的 HTTPS 入口")
    command.add_argument("--port", type=int, help="监听端口，默认沿用上次的端口或自动分配")
    command.add_argument("--bind", choices=("127.0.0.1", "0.0.0.0"), help="监听地址，默认仅本机")
    command.add_argument("--close-grace", type=int, metavar="SECONDS",
                         help="页面关闭后等待多少秒仍未重新打开就收卷，默认 10")
    command.add_argument("--close-action", choices=("hand-in", "park"),
                         help="直接关闭页面时：hand-in 收卷（默认），park 只保存草稿并继续等待")
    command.add_argument("--timeout", type=duration, metavar="DURATION",
                         help="作答期限，如 30m、2h、1d；到期生成 expired 回执，不算用户确认")
    command.add_argument("--remind", type=duration, metavar="DURATION", help="每隔多久提醒一次仍未交卷")
    command.add_argument("--remind-max", type=int, metavar="N", help="最多提醒几次，默认 3")
    command.add_argument("--link-ttl", type=duration, metavar="DURATION",
                         help="答题链接有效期；过期后运行 revoke 换发新链接")
    command.add_argument("--notify", metavar="COMMAND",
                         help="交卷、暂存或提醒时在 shell 中运行的命令，事件 JSON 从标准输入传入")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create", help="生成 Markdown 试卷")
    new.add_argument("spec", type=Path)
    new.add_argument("--out", type=Path, required=True)
    add_serve_options(commands.add_parser("serve", help="展示试卷并等待交卷"))
    add_serve_options(commands.add_parser("resume", help="按上次的设置恢复等待；已交卷时读回回执"))
    look = commands.add_parser("status", help="以 JSON 查看试卷状态、答题链接和下一步")
    look.add_argument("directory", type=Path)
    done = commands.add_parser("ack", help="确认已处理完成事件；重复确认返回退出码 3")
    done.add_argument("directory", type=Path)
    done.add_argument("--event", metavar="EVENT_ID", help="只确认这个事件，已被新事件取代时拒绝")
    stop = commands.add_parser("cancel", help="取消试卷：结束等待，不再按本轮答案继续")
    stop.add_argument("directory", type=Path)
    stop.add_argument("--reason", help="取消原因，写入回执")
    renew = commands.add_parser("revoke", help="撤销当前答题链接并换发新链接")
    renew.add_argument("directory", type=Path)
    many = commands.add_parser("list", help="以 JSON 列出目录下所有试卷的状态，默认 .exam-paper")
    many.add_argument("root", type=Path, nargs="?", default=catalog.DEFAULT_ROOT)
    keep = commands.add_parser("archive", help="把已结束试卷的正式回执复制到归档目录")
    keep.add_argument("directory", type=Path)
    keep.add_argument("--to", type=Path, required=True, metavar="ARCHIVE_ROOT", help="归档根目录，按 task_id 分组")
    chat = commands.add_parser("record", help="记录在聊天中收到的答案，或补全未答完就结束的试卷")
    chat.add_argument("directory", type=Path)
    chat.add_argument("reply", type=Path, help='UTF-8 JSON：{"answers": {...}, "notes": {...}}')
    return parser


SERVE_KEYS = ("bind", "port", "public_url", "close_grace", "close_action", "timeout", "remind", "remind_max",
              "link_ttl", "notify")


def serve_options(parser, args):
    given = {key: getattr(args, key) for key in SERVE_KEYS if getattr(args, key, None) is not None}
    if not 0 <= given.get("port", 0) <= 65535:
        parser.error("--port 须介于 0 和 65535")
    if given.get("close_grace", 1) < 1:
        parser.error("--close-grace 至少为 1 秒")
    if given.get("remind_max", 1) < 1:
        parser.error("--remind-max 至少为 1")
    return given


def stop_on_terminate():
    """Treat SIGTERM like Ctrl-C so an interrupted wait is recorded as stopped."""
    def interrupt(_signum, _frame):
        raise KeyboardInterrupt
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, interrupt)


def run(parser, args):
    if args.command == "create":
        lifecycle.create(args.spec, args.out)
    elif args.command in ("serve", "resume"):
        given = serve_options(parser, args)
        lifecycle.paper_directory(args.directory)
        stop_on_terminate()
        lifecycle.serve(args.directory, given, resume=args.command == "resume", open_page=not args.no_open)
    elif args.command == "status":
        print(json_text(lifecycle.status(lifecycle.paper_directory(args.directory))), end="")
    elif args.command == "ack":
        event = lifecycle.ack(lifecycle.paper_directory(args.directory), args.event)
        print(f"已确认完成事件 {event['event_id']}（{event['status']}）。回执：{event['answers_path']}")
    elif args.command == "cancel":
        lifecycle.cancel(lifecycle.paper_directory(args.directory), args.reason)
        print("已取消试卷，不再按本轮答案继续。草稿保留在 answers.json。")
    elif args.command == "revoke":
        url = lifecycle.revoke(lifecycle.paper_directory(args.directory))
        if url is None:
            print("原答题链接已撤销。下次运行 resume 时会使用新链接。")
        else:
            print(f"原答题链接已撤销。新答题链接：\n{url}")
    elif args.command == "list":
        print(json_text(catalog.list_papers(args.root)), end="")
    elif args.command == "archive":
        print(catalog.archive(lifecycle.paper_directory(args.directory), args.to))
    elif args.command == "record":
        lifecycle.record(args.directory, args.reply)


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        run(parser, args)
    except KeyboardInterrupt:
        print("已停止等待，可运行 resume 恢复。", file=sys.stderr)
        return 130
    except AlreadyHandled as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_HANDLED
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
