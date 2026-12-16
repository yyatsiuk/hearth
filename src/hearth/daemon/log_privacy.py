"""Render address tokens in diagnostics as origins and abbreviate the owner's home."""

import re
import sys
from functools import lru_cache
from urllib.parse import unquote

from hearth.system.files import short_path

_ADDRESS = re.compile(
    r"(?:(?<![\w.+-])(?P<scheme>[a-z][a-z0-9+.-]*)(?::|%3a)|(?<![\w/%\\.-]))"
    r"(?P<slashes>//|%2f%2f)(?P<rest>[^\s]*)",
    re.IGNORECASE | re.ASCII,
)
_AUTHORITY = re.compile(r"(?:[\w.-]+|\[[a-f\d:.]+\])(?::\d{1,5})?", re.ASCII | re.I)
_SLASHES = r"[\\/]+"
# Keep sibling folder names intact, including suffixes such as "-copy" and ".backup".
_NAME_ENDS = r"(?![\w-]|\.\w)"


def _origin(match: re.Match[str], rest: str) -> str:
    scheme = match["scheme"]
    prefix = f"{scheme}://" if scheme else "//"
    if scheme and scheme.lower() == "file":
        return prefix + "[redacted]"
    if match["slashes"] != "//":
        rest = unquote(rest)
    # Backslashes can delimit a path too. Never print an unvalidated authority.
    location = re.split(r"[?#]", rest, maxsplit=1)[0].replace("\\", "/")
    first, _, path = location.partition("/")
    authority = first.rsplit("@", 1)[-1]
    if ":" in first and "@" not in first and "@" in path:
        # A slash inside a password can split the userinfo before its @. If both
        # interpretations are valid (e.g. a numeric password), neither host is certain.
        authority = "" if _AUTHORITY.fullmatch(first) else path.partition("@")[2].partition("/")[0]
    return prefix + (authority + "/" if _AUTHORITY.fullmatch(authority) else "") + "[redacted]"


def redact_urls(text: str) -> str:
    return _ADDRESS.sub(lambda match: _origin(match, match["rest"]), text)


def address_argument(value: str) -> str:
    """A leading address occupies this entire argument, including any whitespace."""
    match = _ADDRESS.match(value)
    return _origin(match, value[match.start("rest") :]) if match else value


def abbreviate_home(text: str, home: str) -> str:
    if sys.platform == "win32":
        return _windows_home(home).sub("~", text)
    if home not in text:
        return text
    return re.sub(re.escape(home) + _NAME_ENDS, "~", text)


@lru_cache(maxsize=4)
def _windows_home(home: str) -> re.Pattern[str]:
    """The home folder in every spelling that reaches a log on Windows.

    A path there ignores letter case and takes either slash, `repr` and JSON double its
    backslashes, and programs also name a folder by its short form (`C:\\Users\\RUNNER~1`).
    """
    names = re.split(_SLASHES, home)
    short = re.split(_SLASHES, short_path("\\".join(names)))
    if len(short) != len(names):
        short = names
    folders = (f"(?:{re.escape(a)}|{re.escape(b)})" for a, b in zip(names, short, strict=True))
    return re.compile(_SLASHES.join(folders) + _NAME_ENDS, re.IGNORECASE)
