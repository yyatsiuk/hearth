"""What a job posting page's own text states: its head block, pay sentences and status.

Read from the page as drawn (place_text.page_lines), from the posting's heading to the
first section about other jobs ("Similar Jobs", "More jobs at"): builtin.com printed three
other jobs' "NNK-NNK Annually" lines below its own "250K-280K Annually" (2026-11-26), and
none of them is this posting's pay.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise

from hearth.engine.extract.place.text import Line

_OTHER_JOBS = re.compile(
    r"\b(?:similar|related|recommended|more|other)\b.{0,30}\b(?:jobs?|roles|positions|"
    r"openings|companies)\b|\bjobs you may\b|\bpeople also\b",
    re.I,
)
_MONEY = r"(?:USD\s?|US\$|\$|£|€)?\s?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?\s?[kK]?"
_UNIT = (
    r"(?:a year|per year|annually|/\s?yr|/\s?year|a month|per month|/\s?mo|an hour|per hour|"
    r"hourly|/\s?hr|/\s?hour)"
)
_CHIP = re.compile(
    rf"^(?P<label>[A-Za-z ]{{0,24}}:?\s*)?(?P<amount>(?:up to |from )?{_MONEY}"
    rf"(?:\s*(?:-|\u2013|to)\s*{_MONEY})?)\s*(?P<unit>{_UNIT})\b",
    re.I,
)
_STATED = re.compile(
    rf"(?:{_MONEY}\s*(?:-|\u2013|to|and)\s*{_MONEY}|\b(?:up to|starting at|from)\s+{_MONEY})",
    re.I,
)
_PAY_WORDS = re.compile(
    r"\b(?:salary|pay|compensation|wage|cash|base|range|hourly|annual|OTE|on-target|"
    r"earnings|per year|per hour)\b",
    re.I,
)
_AMOUNT_LINE = re.compile(r"[$€£]\s?\d|\bUSD\s?\d|\d{1,3}(?:,\d{3})+\s*(?:USD|a year|per year)")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_EXPIRED = re.compile(
    r"\b(?:this|the) (?:job|position|posting|job posting|listing|vacancy|role)"
    r"(?: you are trying to view| you were looking for| you are looking for)?"
    r" (?:has |is )?(?:expired|closed|no longer (?:available|active|open)|been filled)\b|"
    r"\bno longer accepting applications\b|\bapplications? (?:are|is) (?:now )?closed\b",
    re.I,
)
_RELATIVE = re.compile(
    r"\bposted\s+(?:(?P<n>\d+|an?|one)\s+(?P<unit>minute|hour|day|week)s?\s+ago|"
    r"(?P<word>today|yesterday|just now))\b",
    re.I,
)
_OPEN = re.compile(
    r"^(?:open|opening and closing dates:?)\s+(\d{1,2}/\d{1,2}/\d{4})\s*(?:to|-|\u2013)\s*"
    r"(\d{1,2}/\d{1,2}/\d{4})$",
    re.I,
)
_HEAD_LINES = 30
_PROSE = 200
_MAX_STATEMENTS = 4
_STATEMENT_CHARS = 260


@dataclass(frozen=True, slots=True)
class Chip:
    text: str
    estimate: bool


@dataclass(frozen=True, slots=True)
class PageText:
    title: str
    head: tuple[str, ...]  # the lines under the posting's heading, before its description
    own: tuple[str, ...]  # the posting's own lines, before any section about other jobs
    first: tuple[str, ...]  # the page's first lines, where a site says a posting expired


def page_text(lines: tuple[Line, ...], title: str) -> PageText | None:
    """The posting's own part of the page, found by its heading."""
    key = title.casefold()
    at = next((i for i, ln in enumerate(lines) if ln.heading and ln.text.casefold() == key), None)
    if at is None:
        at = next((i for i, ln in enumerate(lines) if ln.heading), None)
    if at is None:
        return None
    end = next(
        (
            i
            for i in range(at + 1, len(lines))
            if lines[i].heading and _OTHER_JOBS.search(lines[i].text)
        ),
        len(lines),
    )
    own = lines[at + 1 : end]
    head: list[str] = []
    for line in own[:_HEAD_LINES]:
        if len(line.text) > _PROSE:
            break
        head.append(line.text)
    first = tuple(ln.text for ln in lines[: at + 1][-12:])
    return PageText(lines[at].text, tuple(head), tuple(ln.text for ln in own), first)


def chips(text: PageText) -> list[Chip]:
    """Pay lines in the head block ("250K-280K Annually", "$184,500 - $295,000 a year")."""
    found: list[Chip] = []
    for i, line in enumerate(text.head):
        match = _CHIP.match(line)
        if not match or len(line) > 80:
            continue
        before = text.head[i - 1] if i else ""
        estimate = bool(re.search(r"estimat", f"{line} {before}", re.I))
        found.append(Chip(line, estimate))
    return found


def _labelled_values(lines: tuple[str, ...]) -> list[str]:
    """A pay label and the amount on the line below it: "Annual Salary:" over "$320,000 -
    $405,000 USD" (job-boards.greenhouse.io)."""
    found = []
    for label, value in pairwise(lines):
        if (
            len(label) <= 60
            and label.endswith(":")
            and _PAY_WORDS.search(label)
            and len(value) <= 80
            and _AMOUNT_LINE.search(value)
        ):
            found.append(f"{label} {value}")
    return found


def statements(text: PageText, shown: set[str]) -> tuple[list[str], int]:
    """Sentences of the posting that state a pay range or a ceiling, each as written."""
    found: list[str] = [v for v in _labelled_values(text.own) if v not in shown]
    for line in text.own:
        for part in _SENTENCE.split(line):
            sentence = part.strip()
            if sentence in shown or not (_STATED.search(sentence) and _PAY_WORDS.search(sentence)):
                continue
            if len(sentence) > _STATEMENT_CHARS:
                sentence = sentence[: _STATEMENT_CHARS - 1].rsplit(" ", 1)[0] + "…"
            if sentence not in found:
                found.append(sentence)
    return found[:_MAX_STATEMENTS], max(0, len(found) - _MAX_STATEMENTS)


def expired(text: PageText) -> str:
    """The page's own words that the posting expired or closed, first sentence only."""
    for line in (*text.first, *text.head):
        if match := _EXPIRED.search(line):
            start = line.rfind(".", 0, match.start()) + 1
            end = line.find(".", match.end())
            return line[start : end + 1 if end >= 0 else len(line)].strip()
    return ""


def relative_posted(text: PageText, read: date) -> tuple[str, date | None]:
    """A "Posted 6 Days Ago" label, and its date counted back from the read's own date."""
    for line in text.head:
        if not (match := _RELATIVE.search(line)):
            continue
        label = match[0]
        if word := match["word"]:
            back = 1 if word.lower() == "yesterday" else 0
            return label, read - timedelta(days=back)
        count = 1 if match["n"].lower() in {"a", "an", "one"} else int(match["n"])
        unit = match["unit"].lower()
        days = count * 7 if unit == "week" else count if unit == "day" else 0
        return label, read - timedelta(days=days)
    return "", None


def open_dates(lines: tuple[Line, ...]) -> tuple[str, str] | None:
    """An "Open 11/24/2026 to 12/01/2026" line, as two dates."""
    for line in lines:
        if match := _OPEN.match(line.text):
            return match[1], match[2]
    return None
