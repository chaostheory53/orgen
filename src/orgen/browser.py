"""Open a local page in the person's own GUI browser, or say there is none.

Not `webbrowser`: with no display it falls back to console browsers (w3m, lynx …) that may print the page
and exit 0, so a page "opens" where no person sees it; and the openers it runs write their errors, URL
included, to our stderr, which an MCP client keeps in its logs. Here only GUI openers run, with every
stream on /dev/null, and only their exit status counts."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys


def _command(url: str) -> list[str] | None:
    if sys.platform == "darwin":
        return ["open", url]
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None
    if exe := shutil.which("xdg-open"):
        return [exe, url]
    if exe := shutil.which("gio"):
        return [exe, "open", url]
    return None


def open_url(url: str, *, timeout: float = 5.0) -> bool:
    """True when a GUI opener accepted the URL (exit 0, or still running after `timeout`)."""
    if sys.platform == "win32":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
        except OSError:
            return False
        return True
    cmd = _command(url)
    if cmd is None:
        return False
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError:
        return False
    try:
        return p.wait(timeout) == 0
    except subprocess.TimeoutExpired:
        return True
