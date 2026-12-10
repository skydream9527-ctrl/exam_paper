#!/usr/bin/env python3
"""Build, install and check the exam-paper skill from this repository's source.

build    write a reproducible zip of skills/exam-paper (no caches)
install  copy the skill to a skills folder; refuses to overwrite runtime edits not merged back
check    compare an installed copy with the source; exit 1 when they differ
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "skills" / "exam-paper"
NAME = SOURCE.name
MANIFEST = ".install-manifest.json"
SKIPPED_NAMES = {".DS_Store", MANIFEST}
ZIP_TIME = (1980, 1, 1, 0, 0, 0)


def skill_files(folder: Path) -> dict:
    """Relative POSIX path → sha256 of every file that belongs to the skill."""
    files = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name in SKIPPED_NAMES or path.suffix == ".pyc" \
                or "__pycache__" in path.relative_to(folder).parts:
            continue
        files[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def differences(expected: dict, actual: dict) -> list:
    lines = [f"内容不同：{name}" for name in sorted(expected.keys() & actual.keys()) if expected[name] != actual[name]]
    lines += [f"缺少文件：{name}" for name in sorted(expected.keys() - actual.keys())]
    lines += [f"多出文件：{name}" for name in sorted(actual.keys() - expected.keys())]
    return lines


def source_commit():
    try:
        done = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              encoding="utf-8", check=False, timeout=10)
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


def build(out: Path) -> int:
    files = skill_files(SOURCE)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            # Fixed timestamps and modes make the same source produce the same bytes.
            info = zipfile.ZipInfo(f"{NAME}/{name}", ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if name.endswith(".py") else 0o644) << 16
            archive.writestr(info, (SOURCE / name).read_bytes())
    print(f"已构建 {out}（{len(files)} 个文件）")
    return 0


def unsynced_changes(target: Path) -> list:
    """Edits made in the installed copy since it was installed (or, unmanaged, any difference)."""
    current = skill_files(target)
    manifest_path = target / MANIFEST
    if manifest_path.exists():
        recorded = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
        return differences(recorded, current)
    return differences(skill_files(SOURCE), current)


def install(target: Path, force: bool) -> int:
    if target.name != NAME:
        # Guard against replacing a whole skills folder, e.g. install --force ~/.claude/skills.
        print(f"安装目标须是名为 {NAME} 的目录，例如 ~/.claude/skills/{NAME}。", file=sys.stderr)
        return 1
    if target.exists():
        changes = unsynced_changes(target)
        if changes and not force:
            print(f"{target} 有未同步回源码的修改，已停止安装：", file=sys.stderr)
            print("\n".join(f"  {line}" for line in changes), file=sys.stderr)
            print("先把这些修改合并到 skills/exam-paper，或确认可丢弃后加 --force。", file=sys.stderr)
            return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{NAME}-", dir=target.parent))
    try:
        fresh = staging / NAME
        shutil.copytree(SOURCE, fresh, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        files = skill_files(fresh)
        manifest = {"skill": NAME, "source_commit": source_commit(), "files": files,
                    "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        (fresh / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        previous = None
        if target.exists():
            previous = staging / "previous"
            target.rename(previous)
        try:
            fresh.rename(target)
        except OSError:
            # Put the old copy back before the staging folder is removed.
            if previous is not None:
                previous.rename(target)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(f"已安装到 {target}（{len(files)} 个文件，源码提交 {manifest['source_commit'] or '未知'}）")
    return 0


def check(target: Path) -> int:
    if not target.is_dir():
        print(f"{target} 不存在。", file=sys.stderr)
        return 1
    lines = differences(skill_files(SOURCE), skill_files(target))
    if not lines:
        print(f"{target} 与源码一致。")
        return 0
    print(f"{target} 与源码不一致：")
    print("\n".join(f"  {line}" for line in lines))
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("build", help="构建可复现的 zip")
    pack.add_argument("--out", type=Path, default=ROOT / "dist" / f"{NAME}.zip")
    put = commands.add_parser("install", help="安装到技能目录，例如 ~/.claude/skills/exam-paper")
    put.add_argument("target", type=Path)
    put.add_argument("--force", action="store_true", help="丢弃已安装副本中未同步的修改")
    compare = commands.add_parser("check", help="比对已安装副本与源码")
    compare.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "build":
            return build(args.out)
        if args.command == "install":
            return install(args.target, args.force)
        return check(args.target)
    except (OSError, ValueError, KeyError) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
