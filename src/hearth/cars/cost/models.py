"""Frozen inputs, cost lines and source observations."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from hearth.cars.contracts import Coverage, Ref
from hearth.cars.cost.curve import Curve
from hearth.models import Frozen

type CostKind = Literal[
    "Fuel", "Electricity", "Depreciation", "Insurance", "Maintenance and repairs"
]
type EnergyKind = Literal[
    "Regular Gasoline", "Midgrade Gasoline", "Premium Gasoline", "Diesel", "Electricity"
]


class Assumptions(Frozen):
    years: Annotated[StrictInt, Field(ge=1, le=50)] = 5
    miles_per_year: Annotated[StrictInt, Field(ge=0, le=1_000_000)] = 12_000


class Vehicle(Frozen):
    year: int
    make: str
    model: str


class CostLine(Frozen):
    name: CostKind
    period_usd: Decimal
    source: tuple[Ref, ...]
    basis: str


class VehicleCost(Frozen):
    vehicle: Vehicle | None
    configuration: str | None = None
    configuration_source: Ref | None = None
    lines: tuple[CostLine, ...] = ()
    omitted: tuple[str, ...]
    coverage: tuple[Coverage, ...] = ()
    notes: tuple[str, ...] = ()
    curve: Curve | None = None
    listings_sources: tuple[Ref, ...] = ()
    listings_platforms: tuple[str, ...] = ()
    listings_scope: str = ""

    @property
    def total_usd(self) -> Decimal | None:
        return sum((line.period_usd for line in self.lines), Decimal(0)) if self.lines else None


class CostReport(Frozen):
    assumptions: Assumptions
    cases: tuple[VehicleCost, ...]
