"""Calendar periods and the printed wording that identifies them in a page or passage."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from pydantic import TypeAdapter, ValidationError

MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
YEAR = r"(?:19|20)\d{2}"
DAY = re.compile(rf"(?:{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH}),?", re.I)
DATE = re.compile(rf"{DAY.pattern}\s+{YEAR}", re.I)
PERIOD = re.compile(rf"{YEAR}|{DATE.pattern}|[1-4]Q(?:\d{{2}}|{YEAR})", re.I)
QUALIFIER = re.compile(
    rf"(?:(?:fiscal\s+)?(?:\w+\s+){{0,2}}(?:years?|months?|weeks?|quarters?)\s+ended"
    rf"|as\s+(?:of|at))(?:\s+{DAY.pattern})?",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Period:
    first: date
    last: date
    label: str

    def relation(self, other: "Period") -> int:
        if self.last < other.first:
            return -1
        return int(self.first > other.last)


@dataclass(frozen=True, slots=True)
class RequestPeriod:
    period: Period
    latest: bool = False

    def note(self, stated: "StatedPeriod") -> str:
        if stated.period.relation(self.period) >= 0 or (self.latest and not stated.bounded):
            return ""
        if stated.bounded:
            if not stated.explicit:
                return f"Listing period before {self.period.label}"
            return f"Period ended before {self.period.label}"
        if stated.kind in {"Published", "Updated", "Date"}:
            return f"Date before {self.period.label}"
        return ""


@dataclass(frozen=True, slots=True)
class StatedPeriod:
    kind: str
    period: Period
    bounded: bool = True
    explicit: bool = True

    @property
    def label(self) -> str:
        return f"{self.kind}: {self.period.label}"


@dataclass(frozen=True, slots=True, kw_only=True)
class _YearFirst(StatedPeriod):
    # Resolve the established year against competing page fields and metadata before refining it.
    precise: Period


_SAVED: TypeAdapter[tuple[StatedPeriod, ...]] = TypeAdapter(tuple[StatedPeriod, ...])


def encode_dates(dates: tuple[StatedPeriod, ...]) -> str:
    return _SAVED.dump_json(dates).decode()


def saved_dates(value: str) -> tuple[StatedPeriod, ...] | None:
    try:
        return _SAVED.validate_json(value)
    except ValidationError:
        # A damaged or incompatible projection can be rebuilt from the stored page text.
        return None


# A list item can explain somebody else's date. Only a clock, zone and closing punctuation
# may follow a complete dateline on this route.
_DATELINE_END = re.compile(
    r"(?:[, \t]+(?:at )?(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?: ?[AP]M)?)?"
    r"(?:\s*(?:UTC|GMT|Z|[ECMP][DS]T|CEST|CET|BST|JST|AEST|AEDT)(?:[+-]\d{2}:?\d{2})?|\s*[+-]\d{2}:?\d{2})?"
    r"[\s.)\]]*",
    re.I,
)


def year_first(year: str, month: str, day: str) -> re.Pattern[str]:
    # A year followed by a named month states a more precise date than the bare year.
    return re.compile(rf"{year}\s+{month}\.?(?:\s+{day}(?![:\d]))?(?!\w|[./-]\d)", re.I)


def chronological(dates: dict[str, StatedPeriod]) -> bool:
    pub, rev = dates.get("Published"), dates.get("Updated")
    return not pub or not rev or (rev.period != pub.period and rev.period.last >= pub.period.first)


@dataclass(frozen=True, slots=True)
class LabelledPeriods:
    label: re.Pattern[str]
    ranges: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    dates: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    calendar: Callable[[str], Period | None]
    span: Callable[[str, str], Period | None]

    def labelled(
        self, line: str, *, complete: bool = False, established: bool = False
    ) -> StatedPeriod | None:
        if not (label := self.label.match(line)) or not label.lastgroup:
            return None
        kind = label.lastgroup.title()
        text = line[label.end() :]
        day_range, full_range, year_range = self.ranges
        year_first, date_token, year_token = self.dates
        match = (
            day_range.match(text)
            or full_range.match(text)
            or year_range.match(text)
            or year_first.match(text)
            or date_token.match(text)
            or year_token.match(text)
        )
        if not match or (complete and not _DATELINE_END.fullmatch(text[match.end() :])):
            return None
        if match.re is day_range:
            month, first, last, end_month, end_day, year = match.groups()
            period = self.span(
                f"{month} {first} {year}", f"{end_month or month} {end_day or last} {year}"
            )
        elif match.re in (full_range, year_range):
            period = self.span(match[1], match[2])
        else:
            period = self.calendar(match[0])
            if established and match.re is year_first and (year_period := self.calendar(text[:4])):
                if period:
                    return _YearFirst(kind, year_period, bounded=False, precise=period)
                period = year_period
            return StatedPeriod(kind, period, bounded=False) if period else None
        return StatedPeriod(kind, period, bounded=kind == "Effective") if period else None

    def resolve(self, found: dict[str, StatedPeriod], today: date) -> tuple[StatedPeriod, ...]:
        precise = {
            key: StatedPeriod(stated.kind, stated.precise, bounded=False)
            if isinstance(stated, _YearFirst)
            and (key == "Effective" or stated.precise.first <= today + timedelta(days=1))
            else stated
            for key, stated in found.items()
        }
        if not chronological(precise):
            if chronological(found):
                # Keep the established revision when refining publication would erase it.
                precise.update({key: found[key] for key in ("Published", "Updated")})
            else:
                del precise["Updated"]
        return tuple(
            precise[k] for k in ("Published", "Updated", "Effective", "Period") if k in precise
        )
