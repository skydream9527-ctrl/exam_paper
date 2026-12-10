"""Answer links: the session token, public entry points and revoked tokens."""

import argparse
import hashlib
import re
import secrets
from pathlib import Path
from typing import Optional
from urllib.parse import SplitResult, urlsplit

from files import write_atomic

TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")
TOKEN_FILE = ".session-token"
LEGACY_TOKEN_FILE = ".remote-token"


def https_endpoint(value: str) -> SplitResult:
    try:
        endpoint = urlsplit(value)
        if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?", endpoint.netloc):
            raise ValueError
        if endpoint.scheme != "https" or endpoint.port == 0 or re.search(r"[\s?#]", value):
            raise ValueError
        if re.search(r"[^A-Za-z0-9._~/-]|//", endpoint.path) or any(
            part in {".", ".."} for part in endpoint.path.split("/")
        ):
            raise ValueError
    except ValueError as exc:
        raise argparse.ArgumentTypeError("请提供 HTTPS 入口，可带路径前缀，例如 https://papers.example.com/agent。") from exc
    host = endpoint.netloc.lower()
    if endpoint.port == 443:
        host = host.rsplit(":", 1)[0]
    elif endpoint.port is not None:
        host = f'{host.rsplit(":", 1)[0]}:{endpoint.port}'
    return urlsplit(f"https://{host}{endpoint.path}")


def build_url(token: str, port: int, endpoint: Optional[SplitResult] = None) -> str:
    if endpoint is not None:
        return f"https://{endpoint.netloc}{endpoint.path.rstrip('/')}/{token}/"
    return f"http://127.0.0.1:{port}/{token}/"


def read_token(directory: Path) -> Optional[str]:
    """The saved session token, or None for a paper that was never served."""
    for name in (TOKEN_FILE, LEGACY_TOKEN_FILE):
        path = directory / name
        if path.exists():
            saved = path.read_text(encoding="ascii").strip()
            if not TOKEN.fullmatch(saved):
                raise ValueError("答题链接标识无法恢复。")
            return saved
    return None


def new_token(directory: Path) -> str:
    token = secrets.token_urlsafe(24)
    write_atomic(directory / TOKEN_FILE, token + "\n")
    (directory / LEGACY_TOKEN_FILE).unlink(missing_ok=True)
    return token


def session_token(directory: Path) -> str:
    """Keep the token across restarts so the link the user holds stays valid."""
    return read_token(directory) or new_token(directory)


def fingerprint(token: str) -> str:
    """Revoked tokens are remembered by hash so the session never stores a usable link."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:24]


def mentions_revoked(path: str, revoked: "frozenset[str]") -> bool:
    return any(TOKEN.fullmatch(part) and fingerprint(part) in revoked for part in path.split("/"))
