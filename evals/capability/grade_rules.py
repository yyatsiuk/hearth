"""Deterministic grading rules. Exact matches consume the whole proposed answer."""

import re
from collections.abc import Sequence
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlsplit

DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%Y/%m/%d")
GROUPED = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
URL = re.compile(r"https?://[^\s<>\[\]()]+", re.IGNORECASE)
FENCE = re.compile(
    r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n(?P<body>.*?)^(?P=fence)[ \t]*$", re.M | re.S
)


def final_text(reply: str) -> str:
    markers = list(re.finditer(r"(?im)^\s*ANSWER:[ \t]*", reply))
    return (reply[markers[-1].end() :] if markers else reply).strip()


def normal_value(text: str) -> str:
    text = " ".join(text.split()).casefold()
    if GROUPED.fullmatch(text):
        return text.replace(",", "")
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def exact_value(answer: str, gold: Sequence[str]) -> bool:
    return normal_value(answer) in {normal_value(form) for form in gold}


def code_hashes(text: str) -> tuple[str, str]:
    lines = [
        line.rstrip(" \t") for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    strict = "\n".join(lines).strip("\n")
    lenient = "".join(strict.split())
    return sha256(strict.encode()).hexdigest(), sha256(lenient.encode()).hexdigest()


def fenced_hashes(reply: str) -> tuple[str, str] | None:
    blocks = FENCE.findall(reply.replace("\r\n", "\n").replace("\r", "\n"))
    if len(blocks) != 1:
        return None
    return code_hashes(blocks[0][1])


def exact_code(reply: str, strict: Sequence[str], lenient: Sequence[str]) -> tuple[bool, bool]:
    hashes = fenced_hashes(reply)
    if hashes is None:
        return False, False
    return hashes[0] in strict, hashes[1] in lenient


def answered_url(reply: str) -> str | None:
    urls = {url.rstrip(".,") for url in URL.findall(reply)}
    return next(iter(urls)) if len(urls) == 1 else None


def canonical_url(url: str) -> tuple[str, int | None, str] | None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().removeprefix("www.")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not host or parts.username is not None:
        return None
    default = 443 if parts.scheme == "https" else 80
    return host, None if port == default else port, parts.path.rstrip("/")


def exact_url(answer: str, gold: Sequence[str]) -> bool:
    # A sentence can mention the right URL while explicitly rejecting it. Only automate
    # a standalone link. Other responses go to the blind document comparison.
    text = answer.strip()
    markdown = re.fullmatch(r"\[[^\]]*\]\((https?://[^\s]+)\)", text, re.I)
    if markdown:
        text = markdown.group(1)
    elif text.startswith("<") and text.endswith(">"):
        text = text[1:-1]
    if not URL.fullmatch(text):
        return False
    parsed = canonical_url(text)
    return parsed is not None and any(canonical_url(form) == parsed for form in gold)
