"""Closures and special hours the page states for named dates, as the page writes them.

On Thanksgiving 2026 the place facts gave sjpl.org's regular week while the page said
"Today: Thanksgiving Holidays / Closed until 8:00am Saturday" and listed "Thanksgiving
Holidays / Thursday, November 26, 2026 - Friday, November 27, 2026 / Closed All Day";
costco.com said "Thanksgiving Day: Closed". Lines are taken only from parts of the page
about hours (their heading names hours, holidays, closures or today), so a news item
that mentions a holiday is not one. The reader does not decide what today is: a page's
"Today" line is quoted as the page's own.
"""

import re
from collections.abc import Iterator

from hearth.engine.extract.place.text import Line

_CLOSURE_SECTION = re.compile(r"\b(?:closures?|holidays?|special hours|holiday hours)\b", re.I)
_TODAY_SECTION = re.compile(r"^today'?s?\b|\btoday'?s hours\b", re.I)
_HOURS_SECTION = re.compile(r"\b(?:hours?|schedule|open(?:ing)?)\b", re.I)
_HOLIDAY = re.compile(
    r"\b(?:thanksgiving|christmas|new year'?s|easter|memorial day|independence day|"
    r"fourth of july|july 4(?:th)?|labor day|veterans'? day|martin luther king|mlk day|"
    r"presidents'? day|juneteenth|columbus day|indigenous peoples'? day|black friday|"
    r"good friday|boxing day|holidays?)\b",
    re.I,
)
_DATE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|"
    r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b",
    re.I,
)
# "opens" alone is not a state: "Get Directions, opens a new window" (sjpl.org).
_STATE = re.compile(
    r"\bclosed\b|\bclosing\b|\bopens? (?:at|until|from)\b|\bopen 24\b|"
    r"\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b|\bhours may\b",
    re.I,
)
_WEEKDAY_START = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b", re.I)
_BARE = re.compile(r"^(?:opening |business |our )?hours:?$", re.I)
_LINE_CHARS = 120
_MAX_STATEMENTS = 6
_MAX_CHARS = 300


def _dated(text: str) -> bool:
    return bool(_HOLIDAY.search(text) or _DATE.search(text))


def _joined(parts: list[str]) -> str:
    text = parts[0]
    for part in parts[1:]:
        text += (" " if text.endswith(":") else " · ") + part
    return text[:_MAX_CHARS]


def _run(lines: tuple[Line, ...], i: int, *, whole: bool) -> list[str]:
    """Line i and the short lines after it that continue its statement."""
    parts = [lines[i].text]
    named = bool(_HOLIDAY.search(lines[i].text))
    for later in lines[i + 1 : i + (8 if whole else 3)]:
        text = later.text
        if later.heading or later.section != lines[i].section or len(text) > _LINE_CHARS:
            break
        next_day = _WEEKDAY_START.match(text) and not _DATE.search(text)
        if not whole and (next_day or text.lower().startswith("today")):
            break  # the next day's own line ("Thu., Nov. 26" is today's date, not a day)
        # "Christmas Eve:" after "Thanksgiving Day: Closed" starts the next statement.
        if text.endswith(":") or (named and whole and _HOLIDAY.search(text)):
            break
        if not (_dated(text) or _STATE.search(text)):
            break
        parts.append(text)
        named = named or bool(_HOLIDAY.search(text))
    return parts


def _statements(lines: tuple[Line, ...]) -> Iterator[tuple[str, str]]:
    i = 0
    while i < len(lines):
        line = lines[i]
        section = line.section
        whole = bool(_CLOSURE_SECTION.search(section) or _TODAY_SECTION.search(section))
        following = lines[i + 1] if i + 1 < len(lines) else None
        # A closure's own name over its date ("Cesar Chavez Day" / "Wednesday, March 31").
        named_date = bool(
            following and following.section == section and _DATE.search(following.text)
        )
        starts = (
            not line.heading
            and len(line.text) <= _LINE_CHARS
            and (
                (whole and (_dated(line.text) or _STATE.search(line.text) or named_date))
                or (
                    _HOURS_SECTION.search(section)
                    and (_HOLIDAY.search(line.text) or line.text.lower().startswith("today"))
                )
            )
        )
        if not starts:
            i += 1
            continue
        parts = _run(lines, i, whole=whole)
        stated = " ".join(parts)
        if _STATE.search(stated) or _CLOSURE_SECTION.search(section):
            label = _label(section, stated)
            yield label, _joined(parts)
        i += len(parts)


def _label(section: str, stated: str) -> str:
    """The heading, when the statement does not say on its own what it is about.

    "UPCOMING CLOSURES" over a list of dates, "Store hours" and "Pharmacy hours" over two
    "Today - Closed" lines (cvs.com); a bare "Hours", or a line that names its holiday
    and says closed, needs none.
    """
    if not section or _BARE.match(section) or stated.lower().startswith(section.lower()):
        return ""
    if stated.lower().startswith("today") and _TODAY_SECTION.search(section):
        return ""
    if _CLOSURE_SECTION.search(section) and _STATE.search(stated):
        return ""
    return section.rstrip(":")


def special_statements(lines: tuple[Line, ...]) -> tuple[list[str], int]:
    """At most six statements, in page order, and how many more there were."""
    found: dict[str, str] = {}
    for label, text in _statements(lines):
        found.setdefault(text, f"{label}: {text}" if label else text)  # one copy of each
    shown = list(found.values())
    return shown[:_MAX_STATEMENTS], max(0, len(shown) - _MAX_STATEMENTS)
