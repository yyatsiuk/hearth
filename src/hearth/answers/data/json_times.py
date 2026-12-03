"""Epoch times and compact dates in time-named fields, shown as ISO dates in UTC."""

import re
from collections.abc import Iterable
from datetime import UTC, date, datetime

from hearth.answers.data.dates import key_words
from hearth.answers.data.tree import Data, Number

# USGS `properties.time` and `updated` are epoch milliseconds; OpenReview's `cdate` and
# `mdate` too (2026-11-26 live checks). openFDA writes `report_date` as 20261019.
_TIME_WORDS = {"time", "timestamp", "date", "updated", "created", "modified", "generated"}
_OPENREVIEW = {"cdate", "mdate", "tcdate", "tmdate", "pdate", "odate", "ddate"}
# An epoch value outside these years is a number that happens to sit in a time field.
_FIRST_YEAR = 1990
_LAST_YEAR = 2100
_COMPACT_DAY = re.compile(r"\d{8}")
_UNITS = {
    "ms": "Times in UTC (to the second), from epoch milliseconds: ",
    "s": "Times in UTC, from epoch seconds: ",
    "day": "Dates from YYYYMMDD: ",
}


def time_named(path: tuple[str, ...]) -> bool:
    """A field whose name says it holds a time or a date (`updated`, `created_at`, `reportDate`)."""
    key = next((part for part in reversed(path) if part not in {"value", "#text"}), "")
    words = key_words(key)
    if not words:
        return False
    if key.casefold() in _OPENREVIEW or (len(words) > 1 and words[-1] == "at"):
        return True
    return bool(set(words) & _TIME_WORDS)


def _epoch(raw: str) -> tuple[str, str] | None:
    if not raw.isdecimal() or len(raw) not in {10, 13}:
        return None
    milliseconds = int(raw) if len(raw) == 13 else int(raw) * 1000
    try:
        moment = datetime.fromtimestamp(milliseconds / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if not _FIRST_YEAR <= moment.year <= _LAST_YEAR:
        return None
    # To the second: OpenReview's five times a record, each 4 characters longer with
    # milliseconds, pushed its venue and authors off the line (2026-11-26 brief, case 2).
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "ms" if len(raw) == 13 else "s"


def _compact_day(text: str) -> str | None:
    if not _COMPACT_DAY.fullmatch(text):
        return None
    try:
        day = date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError:
        return None
    return day.isoformat() if 1900 <= day.year <= _LAST_YEAR else None


def readable(value: Data, path: tuple[str, ...]) -> tuple[str, str] | None:
    """The value as an ISO time or date and its source unit, or None to keep it as it is."""
    if not time_named(path):
        return None
    if isinstance(value, Number):
        return _epoch(value.raw)
    if isinstance(value, str) and (day := _compact_day(value)):
        return day, "day"
    return None


def time_note(fields: Iterable[tuple[str, str]], size: int = 240) -> str:
    """One line naming the fields read from epoch times or compact dates, by unit."""
    by_unit: dict[str, list[str]] = {}
    for label, unit in fields:
        if unit and label not in by_unit.setdefault(unit, []):
            by_unit[unit].append(label)
    parts = []
    for unit, labels in by_unit.items():
        shown = labels[:6]
        more = f" (+{len(labels) - len(shown)} more)" if len(labels) > len(shown) else ""
        parts.append(_UNITS[unit] + ", ".join(shown) + more + ".")
    text = " ".join(parts)
    return text if len(text) <= size else text[: size - 1].rstrip() + "…"
