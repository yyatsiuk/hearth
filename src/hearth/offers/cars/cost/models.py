"""Frozen inputs, cost lines and source observations."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from hearth.models import Frozen
from hearth.offers.cars.contracts import Coverage, Ref
from hearth.offers.cars.cost.curve import Curve

type CostKind = Literal[
    "Fuel", "Electricity", "Energy", "Depreciation", "Insurance", "Maintenance and repairs"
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
    upper_period_usd: Decimal | None = None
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

    @property
    def upper_total_usd(self) -> Decimal | None:
        if any(line.upper_period_usd is not None for line in self.lines):
            return sum(
                (
                    line.upper_period_usd if line.upper_period_usd is not None else line.period_usd
                    for line in self.lines
                ),
                Decimal(0),
            )
        return None


class CostReport(Frozen):
    assumptions: Assumptions
    cases: tuple[VehicleCost, ...]
