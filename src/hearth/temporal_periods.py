"""Calendar periods and their stored representation in a full-page reading."""

from dataclasses import dataclass
from datetime import date

from pydantic import TypeAdapter, ValidationError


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
