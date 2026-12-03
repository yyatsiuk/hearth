"""Physical inventory and delivery availability are distinct geographic observations."""

from collections import Counter
from collections.abc import Iterable
from typing import Literal

from pydantic import Field

from hearth.models import Frozen
from hearth.offers.cars.analysis.evidence import claims, labels
from hearth.offers.cars.contracts import Report, Row

type LocationBucket = Literal[
    "in_bounds", "search_from_zip", "delivery_to_zip", "delivery_zip_unconfirmed", "unchecked"
]


def bucket(row: Row) -> LocationBucket:
    if claims(row, "unchecked_bound"):
        return "unchecked"
    scopes = labels(row, "location_scope")
    if "in bounds" in scopes or not scopes:
        return "in_bounds"
    if "search from zip" in scopes:
        return "search_from_zip"
    if "delivery to zip" in scopes:
        return "delivery_to_zip"
    return "delivery_zip_unconfirmed" if "delivery zip unconfirmed" in scopes else "unchecked"


class LocationCounts(Frozen):
    in_bounds: int = 0
    search_from_zip: int = Field(default=0, exclude_if=lambda value: value == 0)
    delivery_to_zip: int = 0
    delivery_zip_unconfirmed: int = 0
    unchecked: int = 0

    @classmethod
    def from_rows(cls, rows: Iterable[Row]) -> "LocationCounts":
        return cls.model_validate(Counter(bucket(r) for r in rows))

    def description(self, zip_code: str | None = None) -> str:
        parts = [f"{self.in_bounds:,} in bounds"]
        if self.search_from_zip:
            parts.append(
                f"{self.search_from_zip:,} searched from {zip_code or 'requested ZIP'}"
                " (stock ZIP unknown)"
            )
        if self.delivery_to_zip:
            parts.append(f"{self.delivery_to_zip:,} delivery to {zip_code or 'requested ZIP'}")
        if self.delivery_zip_unconfirmed:
            parts.append(f"{self.delivery_zip_unconfirmed:,} delivery ZIP unconfirmed")
        parts.append(f"{self.unchecked:,} unchecked")
        return " · ".join(parts)


class LocationReport(Report):
    location_counts: LocationCounts | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
