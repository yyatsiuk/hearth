"""Opening hours from a page's own schema.org data, written as one compact line.

Days with the same hours share one part of the line, consecutive days as a range:
"Mon-Thu 8:00-20:00 · Fri-Sat 8:00-18:00 · Sun 13:00-18:00". Nothing is inferred: a
day the data does not list is not shown, and a time is printed as the data gives it.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from hearth.engine.product_data import objects, scalar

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


def _add(week: Week, days: Iterable[int], opening: str) -> None:
    for d in days:
        if opening not in week.setdefault(d, []):
            week[d].append(opening)


def _specification_week(specs: Iterable[Mapping[str, Any]]) -> Week:
    week: Week = {}
    for spec in specs:
        if spec.get("validFrom") or spec.get("validThrough"):
            continue  # a dated entry is special hours, not the regular week
        opening = span(spec.get("opens"), spec.get("closes"))
        values = spec.get("dayOfWeek")
        listed = values if isinstance(values, list) else [values]
        days = [d for v in listed if (d := _day(v)) is not None]
        if opening and days:
            _add(week, days, opening)
    return week


def _text_days(text: str) -> list[int]:
    days: list[int] = []
    for part in text.split(","):
        ends = [_NAMES.get(p.strip().casefold(), -1) for p in part.split("-")]
        if len(ends) > 2 or min(ends) < 0:
            return []
        first, last = ends[0], ends[-1]
        # "Fr-Mo" runs over the weekend.
        wrapped = [*range(first, 7), *range(last + 1)]
        days.extend(range(first, last + 1) if first <= last else wrapped)
    return days


def _text_week(values: object) -> tuple[Week, str]:
    listed = values if isinstance(values, list) else [values]
    # Squarespace writes an empty week as ", , , , , , ".
    texts = [text for v in listed if re.search(r"[A-Za-z0-9]", text := scalar(v))]
    week: Week = {}
    unread = []
    for text in texts:
        matches = list(_TEXT_HOURS.finditer(text))
        if not matches:
            unread.append(text)
        for match in matches:
            days = _text_days(match["days"])
            opening = span(match["opens"], match["closes"])
            if days and opening:
                _add(week, days, opening)
            else:
                unread.append(match[0])
    return week, "; ".join(unread)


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


def regular_hours(item: Mapping[str, Any], resolve: Resolve) -> str:
    """The week from openingHoursSpecification, else from the openingHours text."""
    specs = [resolve(s) for s in objects(item.get("openingHoursSpecification"))]
    week = _specification_week(specs)
    if week:
        return week_line(week)
    text_week, unread = _text_week(item.get("openingHours"))
    line = week_line(text_week) if text_week else ""
    return " · ".join(filter(None, (line, unread[:200])))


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
