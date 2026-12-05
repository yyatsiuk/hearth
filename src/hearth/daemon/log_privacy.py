"""Render address tokens in diagnostics as origins and abbreviate the owner's home."""

import re
from urllib.parse import unquote

_ADDRESS = re.compile(
    r"(?:(?<![\w.+-])(?P<scheme>[a-z][a-z0-9+.-]*)(?::|%3a)|(?<![\w/%\\.-]))"
    r"(?P<slashes>//|%2f%2f)(?P<rest>[^\s]*)",
    re.IGNORECASE | re.ASCII,
)
_AUTHORITY = re.compile(r"(?:[\w.-]+|\[[a-f\d:.]+\])(?::\d{1,5})?", re.ASCII | re.I)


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
    if home not in text:
        return text
    # Keep sibling folder names intact, including suffixes such as "-copy" and ".backup".
    return re.sub(re.escape(home) + r"(?![\w-]|\.\w)", "~", text)
