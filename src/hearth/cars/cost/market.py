"""Adapt the existing used-listings result to asking-price cohorts."""

import re
from dataclasses import dataclass
from typing import cast

from hearth.cars.analysis.evidence import identity, label, numeric, uncertain_odometer
from hearth.cars.contracts import Batch, CarQuery, Coverage, Provider, ReadTarget, Ref, Row
from hearth.cars.cost.carmax import CARMAX
from hearth.cars.cost.curve import Curve, Listing, depreciation_curve
from hearth.cars.cost.models import Assumptions, CostLine, Vehicle
from hearth.cars.cost.reader import InventoryTarget
from hearth.cars.dealers.addresses import Source as RetailSource
from hearth.cars.dealers.addresses import address as retail_address
from hearth.cars.marketplaces.addresses import address
from hearth.cars.marketplaces.listings import UNCHECKED
from hearth.cars.service import Read, research
from hearth.models import Document

_MARKETPLACES = ("autotempest", "autotrader", "truecar")


@dataclass(frozen=True, slots=True)
class Market:
    curve: Curve | None = None
    sources: tuple[Ref, ...] = ()
    coverage: tuple[Coverage, ...] = ()


@dataclass(frozen=True, slots=True)
class _InventoryOnly:
    provider: Provider

    @property
    def key(self) -> str:
        return self.provider.key

    def matches(self, url: str) -> bool:
        return _inventory(self.provider, url)

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        return self.provider.targets(q)

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        return self.provider.parse(q, target, doc).model_copy(update={"followups": ()})


def _inventory(provider: Provider, url: str) -> bool:
    if not provider.matches(url):
        return False
    key = provider.key
    if key in {"carmax", "carvana", "lithia"}:
        selected = retail_address(cast(RetailSource, key), url)
        return selected is not None and selected.role == "inventory"
    if provider.key in _MARKETPLACES:
        result = address(provider.key, url)
        return result is not None and result.listing_id is None
    return False


def inventory_url(url: str, families: tuple[Provider, ...]) -> bool:
    return any(_inventory(provider, url) for provider in families)


def _name(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def _listing(record: Row, vehicle: Vehicle) -> Listing | None:
    if (
        any(claim.field == UNCHECKED for claim in record.claims)
        or _name(label(record, "make")) != _name(vehicle.make)
        or _name(label(record, "model")) != _name(vehicle.model)
        or uncertain_odometer(record)
    ):
        return None
    year = numeric(record, "year")
    odometer = numeric(record, "miles", "mi")
    ask = numeric(record, "ask_usd", "USD")
    if (
        year is None
        or year < 1886
        or int(year) != year
        or odometer is None
        or odometer < 0
        or int(odometer) != odometer
        or ask is None
        or ask <= 0
    ):
        return None
    return Listing(model_year=int(year), mileage=int(odometer), asking_price=ask)


def _sample(rows: tuple[Row, ...], vehicle: Vehicle, year: int) -> tuple[Listing, ...]:
    groups: dict[str, list[Listing]] = {}
    for record in rows:
        listing = _listing(record, vehicle)
        url = label(record, "listing_url")
        if listing and url and listing.model_year <= year:
            key = identity(record) or url
            groups.setdefault(key, []).append(listing)
    # Repeated VINs with differing prices, model years or mileage have no single observation.
    return tuple(values[0] for values in groups.values() if len(set(values)) == 1)


async def market_curve(
    q: CarQuery,
    vehicle: Vehicle,
    read: Read,
    *,
    families: tuple[Provider, ...],
    year: int,
    assumptions: Assumptions,
) -> Market:
    if vehicle.year > year:
        return Market()
    first = max(1886, min(vehicle.year - assumptions.years, year - 10))
    urls = tuple(url for url in q.urls or () if inventory_url(url, families))
    listing_query = CarQuery(
        kind="listings",
        make=vehicle.make,
        model=vehicle.model,
        years=(first, year),
        zip=q.zip,
        radius_mi=q.radius_mi,
        urls=urls or None,
    )
    by_key = {p.key: p for p in families}
    preferred = ("autotrader", "autotempest") if q.zip else ("carmax", "autotempest")
    candidates = (
        tuple(p for p in families if _inventory(p, urls[0]))
        if urls
        else tuple(by_key[key] for key in preferred if key in by_key)
    )
    provider = next((p for p in candidates if urls or p.targets(listing_query)), None)
    if provider is None:
        return Market()

    async def inventory(target: ReadTarget) -> Document:
        return await read(
            InventoryTarget(
                query=listing_query,
                source=target.source,
                url=target.url,
                role=target.role,
            )
        )

    source = _InventoryOnly(CARMAX if provider.key == "carmax" else provider)
    report = await research(listing_query, inventory, families=(source,))
    sampled = _sample(report.rows, vehicle, year)
    citations = tuple(
        Ref(source=c.source, url=c.url, read_at=c.read_at, locator="Used inventory search")
        for c in report.coverage
        if c.read_at is not None and c.status in {"ok", "partial"}
    )
    coverage = tuple(
        c.model_copy(update={"status": "empty", "reason": "No verified used asks with mileage."})
        if not sampled and c.status in {"ok", "partial"}
        else c
        for c in report.coverage
    )
    return Market(
        curve=depreciation_curve(sampled, as_of_year=year) if sampled and citations else None,
        sources=citations,
        coverage=coverage,
    )


def depreciation_cost(market: Market, vehicle: Vehicle, years: int) -> CostLine | None:
    if market.curve is None:
        return None
    start = market.curve.as_of_year - vehicle.year
    end = start + years
    ages = {point.age: point for point in market.curve.points}
    before, after = ages.get(start), ages.get(end)
    if not before or not after or before.median_ask is None or after.median_ask is None:
        return None
    return CostLine(
        name="Depreciation",
        period_usd=before.median_ask - after.median_ask,
        source=market.sources,
        basis=f"Age {start} minus age {end} median asks (n={before.count}, {after.count}). "
        "Uses today's older cohort as a resale proxy. Model-wide, no mileage adjustment.",
    )
