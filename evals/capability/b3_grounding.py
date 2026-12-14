"""Recognize a successful page read from a completed Benchmark 3 tool call."""

import re
import shlex
from pathlib import PurePosixPath

from evals.capability.telemetry import host

_URL = re.compile(r"https?://[^\s\"'\\<>]+")

# A tool can successfully deliver a daemon error, a wall, or a nonzero shell exit.
_REFUSAL = re.compile(
    r"daemon reply failed|daemon is unavailable|could not complete|hearth refused"
    r"|not_rendered|access denied|visitor[ _-]check|bot[ _-]check"
    r"|verify (?:that )?you(?: are|'re) (?:a )?human|checking your browser"
    r"|unable to (?:verify if domain|fetch from)|human-operated browser"
    r"|status:\s*(?:blocked|error|not_found|unsupported|login_wall|consent_wall)"
    r"|\b(?:http(?:/[\d.]+)?|status(?: code)?|error)[: ]+[45]\d\d\b"
    r"|\b[45]\d\d (?:forbidden|not found|unauthorized|too many requests|bad gateway)"
    r"|^\s*(?:error\b|curl:|wget:|command failed|request failed|failed to fetch)"
    r"|exit code[: ]+-?[1-9]\d*",
    re.I | re.M,
)


def _read_name(name: str) -> bool:
    low = name.lower()
    if "search" in low:
        return False
    tokens = ("fetch", "scrape", "evidence", "navigate", "browse", "crawl", "markdown")
    if any(token in low for token in tokens):
        return True
    # Tavily names its page reader extract; wigolo's own extract tool keeps its old reading.
    if low.endswith("tavily_extract"):
        return True
    return low in {"md", "html", "pdf"} or low.endswith(("__md", "__html", "__pdf"))


def _hosts_of(value: object) -> set[str]:
    found: set[str] = set()
    for match in _URL.findall(str(value)):
        name = host(match)
        if name:
            found.add(name.lower())
    return found


def _input_hosts(tool_input: object) -> set[str]:
    if not isinstance(tool_input, dict):
        return set()
    values: list[str] = []
    for key in ("url", "uri", "href"):
        item = tool_input.get(key)
        if isinstance(item, str):
            values.append(item)
    urls = tool_input.get("urls")
    if isinstance(urls, list):
        values.extend(item for item in urls if isinstance(item, str))
    found: set[str] = set()
    for item in values:
        found.update(_hosts_of(item))
    return found


def _download(args: object, page: str) -> bool:
    """Inspect the downloader's arguments, never output, descriptions or a later grep."""
    command = args.get("command") if isinstance(args, dict) else None
    if not isinstance(command, str):
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return False
    if not words or PurePosixPath(words[0]).name not in {"curl", "wget"}:
        return False
    # A URL in a referrer, header, proxy, or request body is not a download target.
    options = {
        "-e",
        "--referer",
        "-H",
        "--header",
        "-x",
        "--proxy",
        "-d",
        "--data",
        "-o",
        "--output",
        "--post-data",
        "-A",
        "--user-agent",
    }
    targets = iter(words[1:])
    found = False
    for word in targets:
        if word[:1] in {";", "|", "&", ">", "<"}:
            break
        if word in options:
            next(targets, None)
            continue
        if word in {"--head", "--spider", "--help", "--version"} or re.fullmatch(
            r"-[a-zA-Z]*I[a-zA-Z]*", word
        ):
            return False
        url = word.removeprefix("--url=")
        if url.startswith(("http://", "https://")) and host(url) == page:
            found = True
    return found


def _text(result: object) -> str:
    """Unwrap Claude content blocks and Cursor's nested MCP success envelope."""
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return "\n".join(_text(item) for item in result)
    if isinstance(result, dict):
        if result.get("is_error") or result.get("isError") or result.get("error"):
            return ""
        for field in ("content", "text", "success", "output"):
            if field in result:
                return _text(result[field])
    return ""


def read_host(name: str, args: object, result: object, page: str, *, shell: bool = False) -> bool:
    if name == "Bash":
        if not shell or not _download(args, page):
            return False
    elif not _read_name(name):
        return False
    text = _text(result).strip()
    if not text or _REFUSAL.search(text):
        return False
    # A successful article can discuss blocked pages. Explicit failures above still win.
    if re.search(r"\bblocked\b", text, re.I) and not re.search(r"^Status: ok\b", text, re.I | re.M):
        return False
    if name == "Bash":
        return True
    # Some clients omit the URL argument. Only then fall back to the returned host.
    return page in (_input_hosts(args) or _hosts_of(text))
