"""Date constraints on one field of a structured record collection."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from hearth.data_tree import Field, Number

_LATEST = re.compile(r"\b(?:newest|latest|most recent)(?:\s+(\d{1,3}))?\b", re.I)
_WINDOW = re.compile(
    r"\b(?:last|past)\s+(\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"\s+(day|week|hour)s?\b",
    re.I,
)
_ISO = r"\d{4}-\d{2}-\d{2}"
_RANGE = re.compile(rf"\b(?:between\s+)?({_ISO})\s+(?:to|through|and|until)\s+({_ISO})\b")
_SINCE = re.compile(rf"\b(since|after|before|through|until)\s+({_ISO})\b")
_DATE_VALUE = re.compile(rf"^(?:{_ISO}(?:[Tt ].*)?|\d{{8}})$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NUMBERS = dict(
    zip(
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"],
        range(1, 11),
        strict=True,
    )
)
_CHRONOLOGY = (
    "start",
    "started",
    "published",
    "publication",
    "issued",
    "released",
    "created",
    "date",
    "year",
    "timestamp",
    "time",
    "updated",
    "modified",
    "ended",
    "resolved",
)


def key_words(key: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", _CAMEL.sub(" ", key).casefold()))


def _date(field: Field) -> datetime | None:
    value = field.value
    key = key_words(field.path[-1]) if field.path else ()
    semantic = set(key).intersection(_CHRONOLOGY)
    try:
        if isinstance(value, Number) and semantic and value.raw.isdecimal():
            # Epoch milliseconds are common in event feeds. Do not interpret short IDs as dates.
            if len(value.raw) in {10, 13}:
                return datetime.fromtimestamp(
                    int(value.raw) / (1000 if len(value.raw) == 13 else 1), UTC
                )
            return None
        if not isinstance(value, str) or len(value) > 64:
            return None
        if _DATE_VALUE.fullmatch(value):
            parsed = datetime.fromisoformat(value)
        elif semantic and len(value) == 4 and value.isdecimal():
            parsed = datetime(int(value), 1, 1)
        elif semantic:
            parsed = parsedate_to_datetime(value)
        else:
            return None
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


@dataclass(frozen=True, slots=True)
class DateRequest:
    query: str
    lower: datetime | None = None
    upper: datetime | None = None
    latest: int = 0
    exclude_lower: bool = False

    @property
    def active(self) -> bool:
        return bool(self.lower or self.upper or self.latest)

    def includes(self, value: datetime) -> bool:
        if self.lower and (value < self.lower or (self.exclude_lower and value == self.lower)):
            return False
        return self.upper is None or value < self.upper

    def note(self, path: str) -> str:
        lower = (
            f"{'after' if self.exclude_lower else 'from'} {self.lower.isoformat()}"
            if self.lower
            else ""
        )
        upper = f"before {self.upper.isoformat()}" if self.upper else ""
        latest = f"newest {self.latest}" if self.latest else ""
        return " ".join(filter(None, (f"Date filter on {path}:", latest, lower, upper))) + "."


def request(query: str, at: datetime) -> DateRequest:
    at = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
    lower = upper = None
    exclude_lower = False
    try:
        if m := _WINDOW.search(query):
            amount = int(m[1]) if m[1].isdecimal() else _NUMBERS[m[1].lower()]
            delta = timedelta(**{m[2].lower() + "s": amount})
            lower, upper = at - delta, at
        elif m := _RANGE.search(query):
            lower = datetime.fromisoformat(m[1]).replace(tzinfo=UTC)
            upper = datetime.fromisoformat(m[2]).replace(tzinfo=UTC) + timedelta(days=1)
        elif m := _SINCE.search(query):
            day = datetime.fromisoformat(m[2]).replace(tzinfo=UTC)
            if m[1].lower() in {"since", "after"}:
                lower = day
                exclude_lower = m[1].lower() == "after"
            else:
                upper = day if m[1].lower() == "before" else day + timedelta(days=1)
        if m:
            query = query[: m.start()] + " " + query[m.end() :]
    except (OverflowError, ValueError):
        pass
    newest = _LATEST.search(query)
    latest = max(1, int(newest[1] or 1)) if newest else 0
    return DateRequest(_LATEST.sub(" ", query), lower, upper, latest, exclude_lower)


def date_field(
    rows: list[list[Field]], q: DateRequest
) -> tuple[tuple[str, ...], list[datetime | None]] | None:
    """Choose a single comparable field. Never substitute a different date for a missing one."""
    if not q.active:
        return None
    dates: dict[tuple[str, ...], dict[int, datetime]] = {}
    for i, row in enumerate(rows):
        for field in row:
            if field.path and (value := _date(field)) is not None:
                dates.setdefault(field.path, {})[i] = value
    if not dates:
        return None
    words = key_words(q.query)

    def score(path: tuple[str, ...]) -> tuple[int, int, int, int]:
        key = key_words(path[-1])
        order = next((i for i, word in enumerate(_CHRONOLOGY) if word in key), len(_CHRONOLOGY))
        exact = int(bool(key) and " ".join(key) in " ".join(words))
        return exact, len(set(key).intersection(words)), -order, len(dates[path])

    chosen = max(dates, key=score)
    return chosen, [dates[chosen].get(i) for i in range(len(rows))]
