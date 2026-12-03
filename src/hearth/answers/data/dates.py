"""Date constraints on one field of a structured record collection."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from hearth.answers.data.tree import Data, Field, Number
from hearth.text.match_text import compatible

QUOTED = re.compile(r'`([^`\n]+)`|"([^"\n]+)"')
_LATEST = re.compile(r"(?<![\w./-])(?:newest|latest|most recent)(?![\w/-]|\.[\w./-])", re.I)
# A dot or dash inside the token belongs to its identifier, as in "newest 17.2" or
# "latest 12-AB". Punctuation after a standalone number can still end the phrase.
_COUNT = re.compile(r"\s+(\d{1,3})(?=\s|$|[.,;!?](?:\s|$))")
_WINDOW = re.compile(
    r"\b(?:last|past)\s+(\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"\s+(day|week|hour)s?\b",
    re.I,
)
_ISO = r"\d{4}-\d{2}-\d{2}"
_DATE_END = r"(?![\w/-]|\.[\w./-])"
_RANGE = re.compile(rf"\b(?:between\s+)?({_ISO})\s+(?:to|through|and|until)\s+({_ISO}){_DATE_END}")
_SINCE = re.compile(rf"\b(since|after|before|through|until)\s+({_ISO}){_DATE_END}")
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
    "updated",
    "modified",
    "pushed",
    "date",
    "year",
    "timestamp",
    "time",
    "ended",
    "resolved",
)
_ACTIVITY = {"pulled", "viewed", "downloaded", "accessed", "visited", "read"}
_GENERIC_DATE = {"date", "year", "time", "timestamp"}
_NAME_FIELDS = {
    "id",
    "name",
    "title",
    "label",
    "key",
    "slug",
    "symbol",
    "ticker",
    "version",
    "tag",
    "code",
    "identifier",
    "number",
}


def key_words(key: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", _CAMEL.sub(" ", compatible(key)).casefold()))


def name_field(path: tuple[str, ...]) -> bool:
    """A string identity field, including XML's nested value element."""
    key = next((part for part in reversed(path) if part != "value"), "")
    words = key_words(key)
    return bool(words and words[-1] in _NAME_FIELDS)


def _named_number(tree: Data, number: str) -> bool:
    # Major numbers can name a family. A minor component after a dot is not evidence
    # that a user asking for the newest two items meant the name "2".
    pattern = re.compile(r"(?<![\w.])" + number + r"(?!\w)")
    pending = [(tree, False, False)]
    while pending:
        value, named, in_record = pending.pop()
        if isinstance(value, dict):
            pending.extend(
                (item, (key == "value" and named) or name_field((key,)), in_record)
                for key, item in value.items()
            )
        elif isinstance(value, list):
            pending.extend((item, True, True) for item in value)
        elif (
            in_record
            and named
            and isinstance(value, str)
            and not re.search(r"\s", value)
            and pattern.search(value)
        ):
            return True
    return False


def _outside_quotes(query: str) -> str:
    return QUOTED.sub(lambda m: " " * len(m[0]), query)


def _date(field: Field) -> datetime | None:
    value = field.value
    key = key_words(field.path[-1]) if field.path else ()
    semantic = set(key).intersection(_CHRONOLOGY)
    if (
        name_field(field.path)
        or not isinstance(value, (str, Number))
        or (isinstance(value, str) and len(value) > 64)
    ):
        return None
    try:
        if isinstance(value, Number):
            # Epoch milliseconds are common in event feeds. Do not interpret short IDs as dates.
            if semantic and value.raw.isdecimal() and len(value.raw) in {10, 13}:
                return datetime.fromtimestamp(
                    int(value.raw) / (1000 if len(value.raw) == 13 else 1), UTC
                )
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
    name_number: str = ""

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


def request(query: str, at: datetime, tree: Data) -> DateRequest:
    at = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
    lower = upper = None
    exclude_lower = False
    unquoted = _outside_quotes(query)
    try:
        if m := _WINDOW.search(unquoted):
            amount = int(m[1]) if m[1].isdecimal() else _NUMBERS[m[1].lower()]
            delta = timedelta(**{m[2].lower() + "s": amount})
            lower, upper = at - delta, at
        elif m := _RANGE.search(unquoted):
            lower = datetime.fromisoformat(m[1]).replace(tzinfo=UTC)
            upper = datetime.fromisoformat(m[2]).replace(tzinfo=UTC) + timedelta(days=1)
        elif m := _SINCE.search(unquoted):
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
    if not (newest := _LATEST.search(_outside_quotes(query))):
        return DateRequest(query, lower, upper, exclude_lower=exclude_lower)
    end = newest.end()
    count = _COUNT.match(query, end)
    if count and _named_number(tree, count[1]):
        name_number = count[1]
        latest = 1
    else:
        name_number = ""
        latest = max(1, int(count[1])) if count else 1
        end = count.end() if count else end
    remaining = query[: newest.start()] + " " + query[end:]
    return DateRequest(remaining, lower, upper, latest, exclude_lower, name_number)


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
        terms = set(key)
        order = next((i for i, word in enumerate(_CHRONOLOGY) if word in key), len(_CHRONOLOGY))
        exact = int(bool(key) and f" {' '.join(key)} " in f" {' '.join(words)} ")
        date_terms = (set(_CHRONOLOGY) - _GENERIC_DATE) | _ACTIVITY
        # Shared topical words such as "tag" do not ask for an access timestamp.
        named = len(terms.intersection(words, date_terms))
        if terms & _ACTIVITY:
            order += len(_CHRONOLOGY)
        return exact, named, -order, len(dates[path])

    chosen = max(dates, key=score)
    return chosen, [dates[chosen].get(i) for i in range(len(rows))]
