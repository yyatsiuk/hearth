"""One line of opening hours written as text, read into days and one opening.

schema.org's own form ("Mo-Fr 09:00-17:00") and the way pages write it in their data
("Mon-Fri. 9:00am - 8:30pm", "Sun. CLOSED", costco.com's microdata, 2026-11-26) are both
read. A line that is not days followed by times or "closed" is not read at all: it is
shown as the page wrote it, never guessed.
"""

import re

_DAY_NAMES = {
    **dict.fromkeys(("mo", "mon", "monday"), 0),
    **dict.fromkeys(("tu", "tue", "tues", "tuesday"), 1),
    **dict.fromkeys(("we", "wed", "weds", "wednesday"), 2),
    **dict.fromkeys(("th", "thu", "thur", "thurs", "thursday"), 3),
    **dict.fromkeys(("fr", "fri", "friday"), 4),
    **dict.fromkeys(("sa", "sat", "saturday"), 5),
    **dict.fromkeys(("su", "sun", "sunday"), 6),
}
_DAY = (
    r"(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:s|nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?|"
    r"sat(?:urday)?|sun(?:day)?|mo|tu|we|th|fr|sa|su)\.?"
)
_JOIN = r"\s*(?:-|\u2013|\u2014|to|through|thru|,|&|and)\s*"
_DAYS = re.compile(rf"^(?P<days>{_DAY}(?:{_JOIN}{_DAY})*)\s*[:.,]?\s*(?P<rest>.+)$", re.I)
_CLOCK = r"(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*(a\.?m\.?|p\.?m\.?)?"
_RANGE = re.compile(rf"^{_CLOCK}\s*(?:-|\u2013|\u2014|to)\s*{_CLOCK}$", re.I)
_CLOSED = re.compile(r"^closed(?: all day)?\.?$", re.I)
_ALL_DAY = re.compile(r"^(?:open )?24 hours\.?$", re.I)


def _minutes(hour: str, minute: str | None, half: str | None) -> int | None:
    h, m = int(hour), int(minute or 0)
    if half:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if half.lower().startswith("p") else 0)
    if h > 24 or m > 59:
        return None
    return h * 60 + m


def _clock(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}"


def opening(text: str) -> str:
    """ "9:00-20:30", "closed" or "24 hours" for the times part of a line, or ""."""
    text = " ".join(text.split()).strip(" .;")
    if _CLOSED.match(text):
        return "closed"
    if _ALL_DAY.match(text):
        return "24 hours"
    match = _RANGE.match(text)
    if not match:
        return ""
    return _span(_minutes(match[1], match[2], match[3]), _minutes(match[4], match[5], match[6]))


def _span(start: int | None, end: int | None) -> str:
    if start is None or end is None:
        return ""
    if start == end == 0:
        return "closed"  # Google's structured-data convention, as in span()
    if (start, end) == (0, 23 * 60 + 59):
        return "24 hours"
    return f"{_clock(start)}-{_clock(end)}"


def _days(text: str) -> list[int]:
    names = re.split(r"\s*(,|&|\band\b)\s*", text.strip())
    days: list[int] = []
    for part in names:
        if part in {",", "&", "and"} or not part:
            continue
        ends = [
            _DAY_NAMES.get(p.strip(" .").casefold(), -1)
            for p in re.split(r"\s*(?:-|\u2013|\u2014|\bto\b|\bthrough\b|\bthru\b)\s*", part)
        ]
        if len(ends) > 2 or min(ends) < 0:
            return []
        first, last = ends[0], ends[-1]
        # "Fr-Mo" runs over the weekend.
        wrapped = [*range(first, 7), *range(last + 1)]
        days.extend(range(first, last + 1) if first <= last else wrapped)
    return days


def text_opening(text: str) -> tuple[list[int], str] | None:
    """The days and the opening one line of text states, or None when it states neither."""
    match = _DAYS.match(" ".join(text.split()))
    if not match:
        return None
    days, hours = _days(match["days"]), opening(match["rest"])
    return (days, hours) if days and hours else None
