"""Deterministic grading rules. Exact matches consume the whole proposed answer."""

import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from urllib.parse import urlsplit

from evals.capability.tasks import Task, graded_as

DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%Y/%m/%d")
NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
MIDNIGHT = re.compile(r"(\d{4}-\d{2}-\d{2})[t ]00:00:00(?:\.0+)?z?")
TRAILING_NOTE = re.compile(r" (?:\([^()]+\)|\[[^\[\]]+\])$")
UNITS = {
    "B3": {"star", "stars", "row", "rows", "record", "records", "people", "years", "bytes"},
    "B6": {"release", "releases", "version", "versions"},
}
CITATION = re.compile(
    r"\ue200(?:cite|filecite)\ue202[^\ue201]*\ue201|【(?:turn[\w-]+|\d+†[^】]*)】"
)
SOURCE_LIST = re.compile(
    r"(?im)^\s*(?:#{1,6}\s+)?(?:\*\*)?sources:?(?:\*\*)?\s*\n"
    r"(?:[ \t]*(?:[-*]|\d+\.)[ \t]+(?:\[[^\n]*?\]\(https?://[^\n]+\)|https?://\S+)[ \t]*\n?)+\s*\Z"
)

URL = re.compile(r"https?://[^\s<>\[\]()]+", re.IGNORECASE)
FENCE = re.compile(
    r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n(?P<body>.*?)^(?P=fence)[ \t]*$", re.M | re.S
)


def final_text(reply: str) -> str:
    markers = list(re.finditer(r"(?im)^\s*ANSWER:[ \t]*", reply))
    return (reply[markers[-1].end() :] if markers else reply).strip()


def without_citations(text: str) -> str:
    return SOURCE_LIST.sub("", CITATION.sub("", text)).strip()


def unwrapped(text: str, *, identifiers: Sequence[str] = ()) -> str:
    text = " ".join(text.split())
    if not identifiers:
        text = text.casefold()
    text = text.rstrip(".,;:!?")
    wrappers = (
        ("**", "**"),
        ("__", "__"),
        ("*", "*"),
        ("_", "_"),
        ("`", "`"),
        ('"', '"'),
        ("'", "'"),
        ("“", "”"),
        ("\u2018", "\u2019"),
    )
    while text and text not in identifiers:
        for left, right in wrappers:
            if (
                len(text) > len(left) + len(right)
                and text.startswith(left)
                and text.endswith(right)
            ):
                text = text[len(left) : -len(right)].strip().rstrip(".,;:!?")
                break
        else:
            break
    return text


def normal_value(text: str) -> str:
    text = unwrapped(text)
    if NUMBER.fullmatch(text):
        # Decimal equality ignores thousands separators and insignificant decimal zeroes.
        value = format(Decimal(text.replace(",", "")), "f")
        value = value.rstrip("0").rstrip(".") if "." in value else value
        return "0" if value == "-0" else value.lstrip("+")
    # Slashed month/day dates have no default locale. Preserve their order when
    # either field could be the month unless the gold lists an accepted rendering.
    formats: tuple[str, ...] = DATE_FORMATS
    if parts := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
        first, second, year = map(int, parts.groups())
        if 1 <= first <= 12 and 1 <= second <= 12:
            return f"{first:02}/{second:02}/{year:04}"
        formats = ("%d/%m/%Y",) if first > 12 else ("%m/%d/%Y",)
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def plain_value(form: str) -> bool:
    text = unwrapped(form)
    return bool(
        NUMBER.fullmatch(text)
        or re.fullmatch(r"[a-z_][\w.-]*|v?\d+(?:\.\d+)+(?:[-+][\w.-]+)?", text)
        or re.fullmatch(r"\d{4}-\d{2}-\d{2}", normal_value(text))
    )


def answer_forms(answer: str, *, identifiers: Sequence[str] = ()) -> tuple[str, ...]:
    text = unwrapped(answer, identifiers=identifiers)
    # Keep the full value too: a cell can contain literal parentheses or brackets.
    if note := TRAILING_NOTE.search(text):
        return text, unwrapped(text[: note.start()], identifiers=identifiers)
    return (text,)


def cell_value(text: str) -> str:
    # Spreadsheet and CSV readers can emit dates as midnight timestamps.
    if match := MIDNIGHT.fullmatch(text):
        try:
            return datetime.strptime(match[1], "%Y-%m-%d").date().isoformat()
        except ValueError:
            return text
    return normal_value(text)


def exact_value(answer: str, gold: Sequence[str], *, row: str | None = None) -> bool:
    script_row = row is None or row in UNITS
    normalize = cell_value if script_row else normal_value
    candidates = answer_forms(answer) if script_row else (unwrapped(answer),)
    forms: set[str] = set()
    for form in gold:
        text = unwrapped(form)
        # A zero-padded gold cell identifies a code whose digits must be preserved.
        if script_row and NUMBER.fullmatch(text) and re.match(r"[+-]?0\d", text):
            if text in candidates:
                return True
        else:
            forms.add(normalize(text))
    allowed = UNITS.get(row, set()) if row else UNITS["B3"] | UNITS["B6"]
    for candidate in candidates:
        if normalize(candidate) in forms:
            return True
        # Only a bare numeric gold may acquire an optional count unit.
        number, _, unit = candidate.rpartition(" ")
        if (
            unit in allowed
            and NUMBER.fullmatch(unwrapped(number))
            and normal_value(number) in forms
        ):
            return True
    return False


def exact_task_value(task: Task, answer: str, forms: Sequence[str] | None = None) -> bool:
    gold = task.forms if forms is None else forms
    row = graded_as(task.row, task.source_row)
    # GitHub release tags are case-sensitive identifiers, including tags such as 1.10.
    # The fixed tag question also identifies replayed tasks using an invented source URL.
    if row == "B6" and (
        urlsplit(task.url).hostname in {"github.com", "www.github.com", "api.github.com"}
        or task.question.endswith("Give its tag.")
    ):
        return any(candidate in gold for candidate in answer_forms(answer, identifiers=gold))
    return exact_value(answer, gold, row=row)


def code_hashes(text: str) -> tuple[str, str]:
    lines = [
        line.rstrip(" \t") for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    strict = "\n".join(lines).strip("\n")
    lenient = "".join(strict.split())
    return sha256(strict.encode()).hexdigest(), sha256(lenient.encode()).hexdigest()


def fenced_hashes(reply: str) -> tuple[str, str] | None:
    """The one block of the reply; the same block given twice still counts as one."""
    blocks = FENCE.findall(reply.replace("\r\n", "\n").replace("\r", "\n"))
    hashes = {code_hashes(body) for _, body in blocks}
    return hashes.pop() if len(hashes) == 1 else None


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
