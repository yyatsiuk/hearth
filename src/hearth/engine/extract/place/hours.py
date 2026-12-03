"""Opening hours from a page's own schema.org data, one compact line per schedule.

Days with the same hours share one part of the line, consecutive days as a range:
"Mon-Thu 8:00-20:00 · Fri-Sat 8:00-18:00 · Sun 13:00-18:00". Nothing is inferred: a
day the data does not list is not shown, and a time is printed as the data gives it.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from hearth.engine.extract.place.hours_text import text_opening
from hearth.engine.extract.product.data import objects, scalar

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_NAMES = {
    **{name: i for i, name in enumerate(("monday", "tuesday", "wednesday", "thursday"))},
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
    **{short: i for i, short in enumerate(("mo", "tu", "we", "th", "fr", "sa", "su"))},
}
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::\d{2})?")
# "Mo-Fr 09:00-17:00", "Mo,Tu,We 10:00-18:00", "Sa 10:00-14:00" (schema.org openingHours).
_TEXT_HOURS = re.compile(
    r"(?P<days>[A-Za-z]{2}(?:\s*[-,]\s*[A-Za-z]{2})*)\s+"
    r"(?P<opens>\d{1,2}:\d{2})\s*-\s*(?P<closes>\d{1,2}:\d{2})"
)
_MAX_SPECIAL = 6

type Week = dict[int, list[str]]
type Resolve = Callable[[object], Mapping[str, Any]]


def _clock(value: object) -> str:
    match = _TIME.match(scalar(value))
    return f"{int(match[1])}:{match[2]}" if match else ""


def span(opens: object, closes: object) -> str:
    """One opening, as the data states it.

    Google's structured-data guide gives both times as 00:00 for a day closed all day and
    00:00 to 23:59 for a day open around the clock.
    """
    start, end = _clock(opens), _clock(closes)
    if not start or not end:
        return ""
    if start == end == "0:00":
        return "closed"
    if (start, end) == ("0:00", "23:59"):
        return "24 hours"
    return f"{start}-{end}"


def _day(value: object) -> int | None:
    name = scalar(value).rsplit("/", 1)[-1].rsplit(":", 1)[-1].casefold()
    return _NAMES.get(name)


def _minutes_of(opening: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d+):(\d+)-(\d+):(\d+)", opening)
    if not match:
        return None
    a, b, c, d = (int(g) for g in match.groups())
    return a * 60 + b, c * 60 + d


def _clash(stated: list[str], opening: str) -> bool:
    """Two openings one day cannot both have: overlapping times, or closed beside open."""
    for other in stated:
        if other == opening:
            continue
        first, second = _minutes_of(other), _minutes_of(opening)
        if first is None or second is None:
            return True
        if first[0] < second[1] and second[0] < first[1]:
            return True
    return False


def _place(weeks: list[Week], days: list[int], opening: str) -> None:
    """Into the first week where it clashes with nothing; split shifts share a week."""
    for week in weeks:
        if not any(_clash(week.get(d, []), opening) for d in days):
            break
    else:
        week = {}
        weeks.append(week)
    for d in days:
        if opening not in week.setdefault(d, []):
            week[d].append(opening)


def _specification_weeks(specs: Iterable[Mapping[str, Any]]) -> list[Week]:
    weeks: list[Week] = []
    for spec in specs:
        if spec.get("validFrom") or spec.get("validThrough"):
            continue  # a dated entry is special hours, not the regular week
        opening = span(spec.get("opens"), spec.get("closes"))
        values = spec.get("dayOfWeek")
        listed = values if isinstance(values, list) else [values]
        days = [d for v in listed if (d := _day(v)) is not None]
        if opening and days:
            _place(weeks, days, opening)
    return weeks


def _text_weeks(values: object) -> tuple[list[Week], list[str]]:
    listed = values if isinstance(values, list) else [values]
    # Squarespace writes an empty week as ", , , , , , ".
    texts = [text for v in listed if re.search(r"[A-Za-z0-9]", text := scalar(v))]
    weeks: list[Week] = []
    unread: list[str] = []
    for text in texts:
        # One string can hold several entries: "Mo-Fr 09:00-17:00, Sa 10:00-14:00".
        parts = [m[0] for m in _TEXT_HOURS.finditer(text)] or [text]
        for part in parts:
            if read := text_opening(part):
                _place(weeks, *read)
            elif part not in unread:
                unread.append(part)
    return weeks, unread


def _ranges(days: list[int]) -> str:
    parts: list[str] = []
    start = previous = days[0]
    for d in [*days[1:], None]:
        if d is not None and d == previous + 1:
            previous = d
            continue
        parts.append(DAYS[start] if start == previous else f"{DAYS[start]}-{DAYS[previous]}")
        if d is not None:
            start = previous = d
    return ", ".join(parts)


def week_line(week: Week) -> str:
    """Mon to Sun, one part per distinct schedule, in the order of each part's first day."""
    groups: dict[str, list[int]] = {}
    for d in sorted(week):
        groups.setdefault(", ".join(week[d]), []).append(d)
    return " · ".join(f"{_ranges(days)} {hours}" for hours, days in groups.items())


_ORDINALS = ("", "second", "third", "fourth", "fifth", "sixth")


def regular_hours(item: Mapping[str, Any], resolve: Resolve) -> list[tuple[str, str]]:
    """Each schedule on its own labelled line, then any hours as the page wrote them.

    Two lists for the same days (costco.com's member hours) are two schedules, never one
    week with both; a line that is not days and times is shown as written, on its own.
    """
    specs = [resolve(s) for s in objects(item.get("openingHoursSpecification"))]
    weeks: list[Week] = _specification_weeks(specs)
    unread: list[str] = []
    if not weeks:
        weeks, unread = _text_weeks(item.get("openingHours"))
    lines = [
        ("Hours" if i == 0 else f"Hours, {_ORDINALS[min(i, 5)]} list", week_line(week))
        for i, week in enumerate(weeks)
    ]
    if unread:
        lines.append(("Hours as written", "; ".join(unread)[:300]))
    return lines


def special_hours(item: Mapping[str, Any], resolve: Resolve) -> str:
    """Dated hours (holidays, seasons) with their dates, at most six and a count."""
    specs = [
        resolve(s)
        for key in ("specialOpeningHoursSpecification", "openingHoursSpecification")
        for s in objects(item.get(key))
    ]
    entries: list[str] = []
    for spec in specs:
        start, end = scalar(spec.get("validFrom"))[:10], scalar(spec.get("validThrough"))[:10]
        opening = span(spec.get("opens"), spec.get("closes"))
        if not (start or end) or not opening:
            continue
        dates = start if not end or end == start else f"{start} to {end}" if start else f"to {end}"
        entry = f"{dates} {opening}"
        if entry not in entries:
            entries.append(entry)
    shown = " · ".join(entries[:_MAX_SPECIAL])
    more = len(entries) - _MAX_SPECIAL
    return shown + (f" · {more} more dates" if more > 0 else "")
