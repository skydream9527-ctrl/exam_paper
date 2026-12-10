"""Open the answer page in the user's browser when the paper is served on this machine."""

import os
import sys
import webbrowser
from typing import Callable, Optional

# A page left open retries its presence stream every 2 seconds after the service restarts.
RECONNECT_WAIT = 4


def has_display() -> bool:
    if sys.platform == "darwin" or os.name == "nt":
        return True
    return any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER"))


def preferred_browser(url: str, new: int) -> bool:
    # webbrowser.open would fall through to every other browser when the preferred one fails.
    return webbrowser.get().open(url, new=new)


def open_answer_page(url: str, open_url: Callable[..., bool] = preferred_browser) -> Optional[str]:
    """Open url in a new browser tab. Return None on success or the reason it was not opened."""
    if not has_display():
        # A text-mode browser would take over the terminal of a background process.
        return "没有检测到图形界面"
    try:
        opened = open_url(url, new=2)
    except (webbrowser.Error, OSError) as exc:
        return f"启动浏览器失败：{exc}"
    return None if opened else "没有找到可用的浏览器"
