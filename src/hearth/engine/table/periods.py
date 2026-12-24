"""A period a question writes ("2023", "2023-05") and the dated cells that lie in it.

"Fire 2023" on a file whose month column reads 2023-05-01 ignored the year and showed the
file's first rows, and "2023" found no row of a workbook that stores the year as 2023.0
(recorded agent runs, 2026-12-23). A period matches a date only by its own year, month and
day: 2023 is not 20230, 0.2023 or 1.2023.
"""

import re
from collections.abc import Iterable, Iterator
from datetime import date
from functools import lru_cache
from typing import NamedTuple

from hearth.text.match_text import compatible

_ISO = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?(?:[T ]\d{2}:\d{2}.*)?")
_SLASHED = re.compile(r"\d{1,2}/\d{1,2}/(\d{4})(?: \d{1,2}:\d{2}.*)?")  # day or month first
_WHOLE = re.compile(r"(\d+)\.0+")
_PERIOD = r"\d{4}(?:-\d{2}(?:-\d{2})?)?"
_RANGE = re.compile(
    rf"(?<![\w.-])(?:between\s+({_PERIOD})\s+and\s+({_PERIOD})"
    rf"|({_PERIOD})(?:\s*(?:to|through|thru|until|\u2013|\u2014)\s*|\s+-\s+)({_PERIOD})"
    r"|(\d{4})-(\d{4}))(?![\w-])",
    re.I,
)


class Span(NamedTuple):
    """Two periods and all between them, both included."""

    first: str
    last: str

    def holds(self, day: str) -> bool:
        # ISO dates sort as text; a day is compared at the precision the question wrote.
        return self.first <= day[: len(self.first)] and day[: len(self.last)] <= self.last


def spans(source: str) -> tuple[Span, ...]:
    """The ranges a question writes: "2023-01 to 2023-06", "between 2021 and 2023"."""

    def each() -> Iterator[Span]:
        for match in _RANGE.finditer(compatible(source)):
            first, last = (text for text in match.groups() if text)
            if first <= last:
                yield Span(first, last)

    return tuple(each())


@lru_cache(maxsize=8192)
def _written(text: str) -> tuple[str, ...]:
    if match := _ISO.fullmatch(text):
        year, month, day = match.groups()
        if not 1 <= int(month) <= 12 or (day and not 1 <= int(day) <= 31):
            return ()
        return (year, f"{year}-{month}", *((f"{year}-{month}-{day}",) if day else ()))
    # Which of the first two numbers is the month is not known, so only the year is.
    return (match[1],) if (match := _SLASHED.fullmatch(text)) else ()


def periods(cell: object) -> tuple[str, ...]:
    """The year, month and day a date cell lies in, widest first; () for any other cell."""
    if isinstance(cell, date):  # a datetime is one too
        return _written(cell.isoformat()[:10])
    return _written(cell.strip()) if isinstance(cell, str) and len(cell) < 40 else ()


def in_question(
    cell: object, phrases: frozenset[str], ranges: tuple[Span, ...], other: frozenset[str]
) -> frozenset[str]:
    """The question's periods a date cell lies in, less the years `other` columns answer."""
    named = periods(cell)
    if not named:
        return frozenset()
    if held := frozenset(f"{s.first} to {s.last}" for s in ranges if s.holds(named[-1])):
        return held
    ends = {end for span in ranges for end in span}
    return phrases.intersection(named) - other - ends


def whole_number(cell: object, *, dates: bool) -> str:
    """A cell's text with a whole float written plainly: 2023.0 is 2023.

    Text ("2023.0") is read so only in a column that dates its rows: in another it may be a
    version or a code.
    """
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    text = compatible(str(cell)).strip()
    return match[1] if dates and (match := _WHOLE.fullmatch(text)) else text


_YEAR_CELL = re.compile(r"(?:1[89]|20|21)\d\d")


def plain_years(asked: frozenset[str], first: Iterable[object]) -> frozenset[str]:
    """The asked years a column of plain years answers, so a date beside it does not.

    A row of Year 2022 published in January 2023 is not a row of 2023.
    """
    if not any(_YEAR_CELL.fullmatch(whole_number(cell, dates=True)) for cell in first):
        return frozenset()
    return frozenset(filter(_YEAR_CELL.fullmatch, asked))
