"""The date a table row opens with, and the latest or the full date a question asks for.

A row's date is read only at its start, in a written form that cannot be misread: an ISO
date or month ("2026-11-23", "2026-11"), a year and month name ("2026-Nov", EIA's weekly
tables), a slash date ("11/23/2026"), a month name with a day and year or a year ("Nov 23,
2026", "November 2026"), a quarter ("Q3 2026", "2026 Q3") or a bare year ("2025"). A key
keeps the precision the row gives: (year, month, day), with 0 for a part it leaves out.
"""

import re
from calendar import month_abbr, month_name, monthrange

from hearth.text.dates import month_number
from hearth.text.period_text import MONTH, YEAR

type Key = tuple[int, int, int]

_END = r"(?![\w/]|[-.,]\d)"
_FORMS = (
    re.compile(rf"(?P<y>{YEAR})-(?P<m>\d{{1,2}})(?:-(?P<d>\d{{1,2}}))?{_END}"),
    re.compile(rf"(?P<y>{YEAR})[-\s](?P<mon>{MONTH}){_END}", re.I),
    re.compile(rf"(?P<m>\d{{1,2}})/(?P<d>\d{{1,2}})/(?P<y>(?:19|20)?\d{{2}}){_END}"),
    re.compile(rf"(?P<mon>{MONTH})\s+(?P<d>\d{{1,2}}),?\s+(?P<y>{YEAR}){_END}", re.I),
    re.compile(rf"(?P<d>\d{{1,2}})\s+(?P<mon>{MONTH})\s+(?P<y>{YEAR}){_END}", re.I),
    re.compile(rf"(?P<mon>{MONTH}),?\s+(?P<y>{YEAR}){_END}", re.I),
    re.compile(rf"Q(?P<q>[1-4])[\s-]*(?P<y>{YEAR}){_END}", re.I),
    re.compile(rf"(?P<y>{YEAR})[\s-]*Q(?P<q>[1-4]){_END}", re.I),
    re.compile(rf"(?P<y>{YEAR}){_END}"),
)
_MARKUP = re.compile(r"^(?:[-+*]\s+|\d{1,3}[.)]\s+)?[*_]*")
_SEPARATORS = " *_:|-\u2013\u2014"  # between a row's date and the rest of it
_NOTE = re.compile(r"[*_]*\s*(?:\([^()]{1,12}\)|\[\d{1,3}\])?\s*\**")


def _key(match: re.Match[str]) -> Key | None:
    parts = match.groupdict()
    year = int(parts["y"])
    year += 2000 if year < 100 else 0
    if parts.get("q"):
        return year, 3 * int(parts["q"]), 0
    month = month_number(parts["mon"].rstrip(".")[:3]) if parts.get("mon") else None
    if month is None:
        month = int(parts["m"]) if parts.get("m") else 0
    day = int(parts["d"]) if parts.get("d") else 0
    if parts.get("m") and parts.get("d") and "/" in match[0] and month > 12 >= day:
        month, day = day, month  # 23/11/2026 is written day first
    if (parts.get("m") and not 1 <= month <= 12) or month > 12:
        return None
    if parts.get("d") and (not month or not 1 <= day <= monthrange(year, month)[1]):
        return None
    return year, month, day


def _date_at(text: str) -> tuple[Key, str] | None:
    for form in _FORMS:
        if match := form.match(text):
            key = _key(match)
            return (key, text[match.end() :]) if key else None
    return None


def row_date(text: str) -> Key | None:
    """The date a row opens with, when something follows it on the row."""
    start = _MARKUP.match(text)
    found = _date_at(text[start.end() if start else 0 :])
    return found[0] if found and found[1].strip(_SEPARATORS) else None


def cell_date(cell: str) -> Key | None:
    """A table cell that is a date, with at most a short note ("(p)", "[1]")."""
    start = _MARKUP.match(cell)
    found = _date_at(cell[start.end() if start else 0 :])
    return found[0] if found and _NOTE.fullmatch(found[1]) else None


# A question for the newest value. "current dollars", a current account, the Current
# Population Survey and a last name are names, not a time.
_LATEST = re.compile(
    r"\b(?:latest|most recent|newest|current(?:ly)?|last|this (?:week|month|quarter|year))\b"
    r"(?!\s+(?:names?|dollars?|accounts?|population)\b|-dollar)",
    re.I,
)
_EXPLICIT = re.compile(rf"(?<![\w.]){YEAR}(?![\w.])|\b\d{{1,2}}/\d{{1,2}}\b|\b{MONTH}\b", re.I)
_HISTORY = re.compile(r"\b(?:history|timeline|all\s+updates|since\s+\w+)\b", re.I)
_ASKED_DATE = re.compile(
    rf"(?<![\w/.-])(?:{YEAR}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/{YEAR}"
    rf"|{MONTH}\s+\d{{1,2}},?\s+{YEAR}|\d{{1,2}}\s+{MONTH}\s+{YEAR})(?![\w/]|[-.]\d)",
    re.I,
)


def names_period(query: str) -> bool:
    """An explicit date, English month name, or year takes precedence over recency."""
    return bool(_EXPLICIT.search(query))


def asks_for_history(query: str) -> bool:
    return bool(_HISTORY.search(query))


def latest_words(query: str) -> tuple[str, ...]:
    """The words asking for the newest value, unless the question names a date or year.

    A named period wins, as in `temporal.requested_period` ("latest October 2026 CPI").
    """
    if names_period(query):
        return ()
    return tuple(m[0].casefold() for m in _LATEST.finditer(query))


def asked_date(query: str) -> tuple[str, Key] | None:
    """The one full date a question names, as written and as a key."""
    found = [(m[0], parsed[0]) for m in _ASKED_DATE.finditer(query) if (parsed := _date_at(m[0]))]
    return found[0] if len(found) == 1 and found[0][1][2] else None


def full_dates(text: str) -> tuple[tuple[int, int, Key], ...]:
    """Every full date written in a text: where it starts, where it ends, and its key."""
    return tuple(
        (match.start(), match.end(), parsed[0])
        for match in _ASKED_DATE.finditer(text)
        if (parsed := _date_at(match[0])) and parsed[0][2]
    )


def prints_day(text: str, key: Key) -> bool:
    """Whether a month's row prints the key's day: "10/19", "Oct 19"."""
    _, month, day = key
    slash = rf"(?<![\d/])0?{month}/0?{day}(?![\d/])"
    named = rf"\b(?:{month_name[month]}|{month_abbr[month]}\.?)\s+0?{day}\b"
    return bool(re.search(f"{slash}|{named}", text, re.I))
