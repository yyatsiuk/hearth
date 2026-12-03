"""Validated selectors and the reply contract for the housing kinds of `offers`."""

import re
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, StrictInt, field_validator, model_validator

from hearth.models import Frozen
from hearth.offers.cars.contracts import LIMIT_CAP, Coverage, Row
from hearth.tools.caller import arg, words

HomeKind = Literal["rent", "sale"]
HomeSort = Literal["price", "newest", "price_per_sqft"]
Status = Literal["in", "unchecked", "out"]
_Bounds = tuple[StrictInt | None, StrictInt | None]
_FEATURE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 &/'-]{0,38}[A-Za-z0-9]")


class Place(Frozen):
    """A ZIP, a city, or a neighbourhood of a city, as the caller named it."""

    zip: Annotated[str, Field(pattern=r"^[0-9]{5}$")] | None = None
    city: Annotated[str, Field(min_length=2, max_length=40)] | None = None
    state: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None
    hood: Annotated[str, Field(min_length=2, max_length=40)] | None = None
    # For a neighbourhood: the ZIP most of its listings state on the sites that name it.
    zips: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _one_shape(self) -> Self:
        if self.zip is None and (self.city is None or self.state is None):
            raise ValueError("use a ZIP, City, ST or Neighbourhood, City, ST")
        return self

    @property
    def label(self) -> str:
        if self.zip is not None:
            return self.zip
        return ", ".join(part for part in (self.hood, self.city, self.state) if part)


class HomeQuery(Frozen):
    model_config = ConfigDict(hide_input_in_errors=True)

    kind: HomeKind
    place: Place
    radius_mi: Annotated[StrictInt, Field(ge=1, le=50)] | None = None
    price: _Bounds | None = None
    beds: _Bounds | None = None
    baths: Annotated[Decimal, Field(ge=0, le=20)] | None = None
    features: Annotated[tuple[str, ...], Field(max_length=5)] = ()
    state: Literal["active", "sold"] = "active"
    limit: Annotated[StrictInt, Field(ge=1, le=LIMIT_CAP)] = 10
    sort: HomeSort | None = None

    @field_validator("price", "beds")
    @classmethod
    def _ordered(cls, value: _Bounds | None) -> _Bounds | None:
        if value is None:
            return None
        low, high = value
        if low is None and high is None:
            raise ValueError("supply at least one bound")
        if any(bound is not None and bound < 0 for bound in value):
            raise ValueError("use nonnegative bounds")
        if low is not None and high is not None and low > high:
            raise ValueError("the lower bound must be at most the upper bound")
        return value

    @field_validator("features")
    @classmethod
    def _words(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(" ".join(item.split()) for item in value)
        if not all(_FEATURE.fullmatch(item) for item in cleaned):
            raise ValueError("use short words such as in-unit laundry or parking")
        return tuple(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _scope(self) -> Self:
        if self.radius_mi is not None and self.place.zip is None:
            raise ValueError(f"{arg('radius_mi')} requires a ZIP {arg('destination')}")
        if self.state == "sold" and self.kind != "sale":
            raise ValueError(
                words(
                    "state sold applies to home_sale",
                    "--state sold applies to hearth offers home_sale",
                )
            )
        if self.beds and any(bound is not None and bound > 20 for bound in self.beds):
            raise ValueError("use at most 20 beds")
        return self

    @property
    def sold(self) -> bool:
        return self.state == "sold"


class Home(Frozen):
    """One distinct home after joining, with its offers and how it fits the asked bounds."""

    key: str
    # One row per site listing of this home, each claim with the page it came from.
    offers: tuple[Row, ...]
    status: Status
    # Bounds a listing did not state or a page could not settle, and bounds it fails.
    unknown: tuple[str, ...] = ()
    misses: tuple[str, ...] = ()


class SourceCount(Frozen):
    source: str
    rows: int
    in_bounds: int


class HomeReport(Frozen):
    homes: tuple[Home, ...]
    coverage: tuple[Coverage, ...]
    listings: int
    sources: tuple[SourceCount, ...]
    window: tuple[str, str] | None = None
    # Listing pages read to settle an asked feature: (answer, count).
    settled: tuple[tuple[str, int], ...] = ()
    # For a neighbourhood: how each site was asked (neighbourhood, city or ZIP page).
    asked: tuple[tuple[str, str], ...] = ()
