"""Strict parsing of the dates a page states about itself (docs/DESIGN.md section 5, Dates).

A value is accepted only in a format that cannot be misread: ISO 8601 and its reduced forms,
the slash dates of Highwire `citation_*` tags, PubMed's "2016 Jun 3", HTTP dates, and the
string JavaScript's `Date.toString()` writes. Anything else is no date: a wrong date is worse
than none.

Values are kept at the precision the source gave. A timestamp keeps its own UTC offset; a
timestamp without a zone is kept without an offset (ISO 8601 local time) and is never
assumed to be UTC. For the checks such a value may mean any instant from UTC-12 to UTC+14,
and a bare date any instant of that day in any zone.
"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# Earlier than this, a "publication date" is a placeholder (0001-01-01, the 1970 epoch).
EARLIEST_YEAR = 1990
# A page's clock or zone can run a little ahead of the reader's; more than this is an error.
FUTURE_SLACK = timedelta(days=1)
# Time zones in use span UTC-12 to UTC+14.
_EAST = timedelta(hours=14)
_WEST = timedelta(hours=12)
_MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_ISO = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?\s?"
    r"(?:(?P<utc>Z|UTC|GMT)|(?P<offset>[+-]\d{2}(?::?\d{2})?)"
    # Go's default time format (Hugo's .Lastmod) repeats the zone as a name or an offset.
    r"(?:\s+(?:[A-Z]{2,5}|[+-]\d{4}))?)?)?",
    re.I,
)
_REDUCED = re.compile(r"(\d{4})(?:[-/](\d{1,2}))?(?:/(\d{1,2}))?")
_PUBMED = re.compile(r"(\d{4}) ([A-Za-z]{3,9})\.?(?: (\d{1,2}))?")
_HTTP_DATE = re.compile(
    r"(?:[A-Z][a-z]{2}, )?\d{1,2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}(?::\d{2})? (?:GMT|UTC|[+-]\d{4})"
)
_JS_DATE = re.compile(
    r"[A-Z][a-z]{2} ([A-Z][a-z]{2}) (\d{1,2}) (\d{4}) (\d{2}):(\d{2}):(\d{2}) GMT([+-]\d{4})"
    r"(?: \([^()]*\))?"
)


@dataclass(frozen=True, slots=True)
class When:
    """One stated date, normalised, with the span of instants it can mean."""

    text: str  # ISO 8601 at the source's precision: 2026, 2026-11, 2026-11-02 or a timestamp
    earliest: datetime  # aware, UTC
    latest: datetime  # aware, UTC

    @property
    def day(self) -> str:
        """The date as the page states it (in its own offset), without a time."""
        return self.text[:10]

    def overlaps(self, other: When) -> bool:
        return self.earliest <= other.latest and other.earliest <= self.latest


def month_number(word: str) -> int | None:
    word = word.lower()
    for number, name in enumerate(_MONTH_NAMES, 1):
        if word in {name, name[:3]} or (number == 9 and word == "sept"):
            return number
    return None


def _offset(zone: str) -> timezone:
    digits = zone[1:].replace(":", "")
    hours, minutes = int(digits[:2]), int(digits[2:4] or 0)
    if hours > 14 or minutes > 59:
        raise ValueError("offset out of range")
    delta = timedelta(hours=hours, minutes=minutes)
    return timezone(-delta if zone[0] == "-" else delta)


def _instant(moment: datetime) -> When:
    if moment.tzinfo is None:  # an HTTP date with "-0000" says the zone is unknown
        return _local(moment)
    at = moment.astimezone(UTC)
    return When(moment.replace(microsecond=0).isoformat(), at, at)


def _local(moment: datetime) -> When:
    """A wall-clock time in an unknown zone."""
    moment = moment.replace(microsecond=0)
    at = moment.replace(tzinfo=UTC)
    return When(moment.isoformat(), at - _EAST, at + _WEST)


def _period(year: int, month: int | None = None, day: int | None = None) -> When:
    """A calendar date, month or year in an unknown zone."""
    if month is None:
        first, after, text = date(year, 1, 1), date(year + 1, 1, 1), f"{year:04d}"
    elif day is None:
        first = date(year, month, 1)
        after = date(year + month // 12, month % 12 + 1, 1)
        text = f"{year:04d}-{month:02d}"
    else:
        first = date(year, month, day)
        after, text = first + timedelta(days=1), first.isoformat()
    start = datetime(first.year, first.month, first.day, tzinfo=UTC)
    end = datetime(after.year, after.month, after.day, tzinfo=UTC)
    return When(text, start - _EAST, end + _WEST - timedelta(microseconds=1))


def _iso(match: re.Match[str]) -> When:
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    if match[4] is None:
        return _period(year, month, day)
    moment = datetime(year, month, day, int(match[4]), int(match[5]), int(match[6] or 0))
    if match["utc"]:
        return _instant(moment.replace(tzinfo=UTC))
    if match["offset"]:
        return _instant(moment.replace(tzinfo=_offset(match["offset"])))
    return _local(moment)


def _parse(value: str) -> When | None:
    if match := _ISO.fullmatch(value):
        return _iso(match)
    if match := _REDUCED.fullmatch(value):
        month = int(match[2]) if match[2] else None
        return _period(int(match[1]), month, int(match[3]) if match[3] else None)
    if (match := _PUBMED.fullmatch(value)) and (month := month_number(match[2])):
        return _period(int(match[1]), month, int(match[3]) if match[3] else None)
    if (match := _JS_DATE.fullmatch(value)) and (month := month_number(match[1])):
        hour, minute, second = (int(part) for part in match.group(4, 5, 6))
        moment = datetime(int(match[3]), month, int(match[2]), hour, minute, second)
        return _instant(moment.replace(tzinfo=_offset(match[7])))
    if _HTTP_DATE.fullmatch(value):
        return _instant(parsedate_to_datetime(value))
    return None


def parse_when(value: str) -> When | None:
    """The date `value` states, or None when it is not one of the accepted formats."""
    value = " ".join(value.split())
    if not value or len(value) > 100:
        return None
    try:
        return _parse(value)
    except (ValueError, OverflowError):  # a month 13, a day 31 in June, an offset of 25 hours
        return None


def plausible(when: When, read_at: datetime) -> bool:
    """Not a placeholder from before 1990 and not more than a day after the read."""
    return int(when.text[:4]) >= EARLIEST_YEAR and when.earliest <= read_at + FUTURE_SLACK


def _named_date(value: str) -> str:
    parts = value.replace(",", " ").replace(".", "").split()
    if not 2 <= len(parts) <= 3 or len(parts[-1]) != 4 or not parts[-1].isdecimal():
        return ""
    if parts[0].isdecimal() and len(parts) == 3:
        parts[0], parts[1] = parts[1], parts[0]
    if (month := month_number(parts[0])) is None:
        return ""
    if len(parts) == 3 and not parts[1].isdecimal():
        return ""
    day = ""
    if len(parts) == 3:
        try:
            day = f"-{int(parts[1]):02d}"
        except ValueError:  # A numeric field may exceed the interpreter's integer digit limit.
            return ""
    return f"{parts[-1]}-{month:02d}{day}"


@dataclass(frozen=True, slots=True)
class Period:
    first: date
    last: date
    label: str

    def relation(self, other: Period) -> int:
        if self.last < other.first:
            return -1
        return int(self.first > other.last)


def calendar_period(value: str) -> Period | None:
    when = parse_when(value) or parse_when(_named_date(value))
    if when is None:
        return None
    label = when.day
    values = tuple(map(int, label.split("-")))
    year = values[0]
    if len(values) == 1:
        return Period(date(year, 1, 1), date(year, 12, 31), label)
    if len(values) == 2:
        month = values[1]
        return Period(date(year, month, 1), date(year, month, monthrange(year, month)[1]), label)
    day = date.fromisoformat(label)
    return Period(day, day, label)


YEAR = r"(?:19|20)[0-9]{2}"
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?"
    r"|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DAY = r"[0-9]{1,2}"
ISO_DATE = rf"{YEAR}-[0-9]{{2}}(?:-[0-9]{{2}})?"
NAMED_DATE = rf"(?:{_MONTH}\.?\s+{_DAY},?\s+{YEAR}|{_DAY}\s+{_MONTH}\.?\s+{YEAR})"
# Delimit years from identifiers, versions, decimal numbers and partial ISO dates.
YEAR_TOKEN = re.compile(rf"(?<![\w./-][0-9])(?<!\w)(?<![0-9][./-]){YEAR}(?!\w|[-./][0-9])")
DATE_TOKEN = re.compile(
    rf"(?<!\w)(?:{NAMED_DATE}|{_MONTH}\.?\s+{YEAR}|{ISO_DATE})(?!\w|[-./][0-9])", re.I
)
YEAR_RANGE = re.compile(rf"(?<![\w-])({YEAR})\s*[\u2013\u2014-]\s*({YEAR})(?![\w-])")
_RANGE_SEPARATOR = r"\s*(?:[\u2013\u2014-]|\bthrough\b|\buntil\b|\bto\b)\s*"
_DAY_RANGE = re.compile(
    rf"^({_MONTH})\.?\s+({_DAY}){_RANGE_SEPARATOR}({_DAY})"
    rf"(?:\s*(?:&|and)\s*({_MONTH})\.?\s+{_DAY}{_RANGE_SEPARATOR}({_DAY}))?,?\s+({YEAR})\b",
    re.I,
)
_FULL_RANGE = re.compile(
    rf"^({NAMED_DATE}|{ISO_DATE}){_RANGE_SEPARATOR}({NAMED_DATE}|{ISO_DATE})\b", re.I
)


def calendar_span(first: str, last: str) -> Period | None:
    start, end = calendar_period(first), calendar_period(last)
    if start is None or end is None or start.first > end.last:
        return None
    return Period(start.first, end.last, f"{start.label} to {end.label}")


def leading_period(text: str) -> tuple[Period, bool] | None:
    if match := _DAY_RANGE.match(text):
        month, first, last, end_month, end_day, year = match.groups()
        period = calendar_span(
            f"{month} {first} {year}", f"{end_month or month} {end_day or last} {year}"
        )
        return (period, True) if period else None
    if match := _FULL_RANGE.match(text) or YEAR_RANGE.match(text):
        period = calendar_span(match[1], match[2])
        return (period, True) if period else None
    match = DATE_TOKEN.match(text) or YEAR_TOKEN.match(text)
    period = calendar_period(match[0]) if match else None
    return (period, False) if period else None


def field_day(value: str) -> When | None:
    # Year-first slashes identify the same calendar day as ISO; month-first slashes are ambiguous.
    value = re.sub(r"(?<![\w/])(\d{4})/(\d{2})/(\d{2})(?![\w/])", r"\1-\2-\3", value)
    parsed = leading_period(value)
    return parse_when(parsed[0].label) if parsed and not parsed[1] else None
