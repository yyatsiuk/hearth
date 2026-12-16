"""Folder and file names made from page and host text that Windows accepts.

Windows refuses names that macOS and Linux take: `::1` (a host), `example.com.` and a name
with `?` in it. It also reserves device names (`con`, `nul`) with any extension. Names on other
systems stay as they were.
"""

import re
import sys
from pathlib import Path

# The classic limit is 260 characters including the terminating NUL. Windows 11 lifts it
# only when an administrator has switched long paths on.
MAX_PATH = 259

_REFUSED = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Microsoft lists CON, PRN, AUX, NUL, COM and LPT with a digit (superscripts too); CONIN$
# and CONOUT$ are the console's own handles. The COM0 and LPT0 forms are not in every
# version of its page, so they are reserved here as well: no real name is lost to it.
_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])", re.I)


def file_name(name: str) -> str:
    """`name` as this system can store it."""
    return windows_name(name) if sys.platform == "win32" else name


def windows_name(name: str) -> str:
    """`name` with what Windows refuses replaced by `_`, and a device name made ordinary."""
    cleaned = _REFUSED.sub("_", name).rstrip(" .")
    if not cleaned:
        return "_"
    stem, dot, extension = cleaned.partition(".")
    if _DEVICE.fullmatch(stem.rstrip(" ")):
        return f"{stem}_{dot}{extension}"
    return cleaned


def fit(stem: str, folder: str | Path, extra: int = 0) -> str:
    """`stem`, cut on Windows so the path stays within the limit with `extra` more characters.

    `extra` is what the caller adds to the name or below it: a prefix, an extension, or the
    room that the files inside a new folder need.
    """
    if sys.platform != "win32":
        return stem
    room = MAX_PATH - len(str(folder)) - 1 - extra
    return stem[: max(room, 1)]
