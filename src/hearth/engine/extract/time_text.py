"""What a `<time>` element's text and `datetime` attribute say about a date."""

import re
from datetime import date

# A bare day of the month ("9") is a calendar cell's label; a clock ("2:12 PM", "1:23:45") is a
# time of day or a length, and neither names a day.
_DATE_FREE = re.compile(r"\d{1,2}|\d{1,2}:\d{2}(?::\d{2})?(?:\s?[ap]\.?m\.?)?", re.I)
_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:$|[T ]\d{2}:\d{2})")
# A year, alone or jammed against a clock that a flex layout wrote without a space
# ("October 17, 20236:01 PM ET"); a longer digit run is a number, not a year.
_YEAR = re.compile(r"(?<!\d)(?:1\d|20)\d{2}(?:(?!\d)|(?=\d{1,2}:\d{2}))")


def date_free(text: str) -> bool:
    """Whether the shown text is only a day number or a clock."""
    return _DATE_FREE.fullmatch(" ".join(text.split())) is not None


def has_year(text: str) -> bool:
    return _YEAR.search(text) is not None


def stated_day(value: str) -> str:
    """The calendar day a `datetime` value states, exactly as written (no zone conversion).

    A duration ("PT3M"), a clock ("14:12"), a bare year or month and an impossible day
    ("2026-02-30") state no day, so they give "".
    """
    match = _DAY.match(value.strip())
    if match is None:
        return ""
    try:
        return date(int(match[1]), int(match[2]), int(match[3])).isoformat()
    except ValueError:
        return ""
