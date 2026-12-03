"""Build depreciation cohorts from the joined active-listings service."""

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import median
from typing import cast

from hearth.models import Document
from hearth.offers.cars.analysis.asking_fit import market_point
from hearth.offers.cars.analysis.evidence import (
    claims,
    identity,
    labels,
    mileage_interval,
    numeric,
    sale_state,
    uncertain_odometer,
)
from hearth.offers.cars.analysis.market_model import (
    MarketModel,
    MarketPoint,
    fit_market_model,
    project_depreciation,
)
from hearth.offers.cars.analysis.selection import price
from hearth.offers.cars.contracts import (
    Batch,
    CarQuery,
    Coverage,
    Provider,
    Read,
    ReadTarget,
    Ref,
    Row,
)
from hearth.offers.cars.cost.carmax import CARMAX
from hearth.offers.cars.cost.curve import Curve, Listing, depreciation_curve, typical_mileage_sample
from hearth.offers.cars.cost.models import CostLine, Vehicle
from hearth.offers.cars.cost.variant_depreciation import (
    Terms,
    VariantFit,
    projection_line,
    variant_fit,
    variant_line,
)
from hearth.offers.cars.dealers.addresses import Source as RetailSource
from hearth.offers.cars.dealers.addresses import address as retail_address
from hearth.offers.cars.marketplaces.addresses import address
from hearth.offers.cars.marketplaces.listings import for_vehicle
from hearth.offers.cars.model_variants import variant_split
from hearth.offers.cars.service import research
from hearth.offers.cars.vin import normalize_vin

_MARKETPLACES = ("autotempest", "autotrader", "truecar", "autolist", "cargurus")
_WIDE_ZIP = "75201"
_WIDE_RADIUS = 3000
_ZIP_RADIUS = 200


@dataclass(frozen=True, slots=True)
class Market:
    curve: Curve | None = None
    sources: tuple[Ref, ...] = ()
    coverage: tuple[Coverage, ...] = ()
    platforms: tuple[str, ...] = ()
    scope: str = ""
    fit: MarketModel | None = None
    fit_sources: tuple[Ref, ...] = ()
    points: tuple[MarketPoint, ...] = ()
    variant: VariantFit | None = None


@dataclass(frozen=True, slots=True)
class _InventoryOnly:
    provider: Provider
    explicit: str | None

    @property
    def key(self) -> str:
        return self.provider.key

    def matches(self, url: str) -> bool:
        return _inventory(self.provider, url)

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        if self.explicit:
            return (ReadTarget(source=self.key, url=self.explicit, role="inventory"),)
        if not q.zip and self.key in {"autotrader", "truecar"}:
            # These public forms require a city. The reference ZIP enables their widest request.
            q = q.model_copy(update={"zip": _WIDE_ZIP, "radius_mi": _WIDE_RADIUS})
        if self.key == "autotrader" and ((q.make or "").casefold(), (q.model or "").casefold()) == (
            "ford",
            "f-150",
        ):
            # Autotrader's public inventory slug is f150; displayed rows still match F-150.
            q = q.model_copy(update={"model": "F150"})
        return tuple(t for t in self.provider.targets(q) if self.matches(t.url))

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        return self.provider.parse(q, target, doc).model_copy(update={"followups": ()})


def _inventory(provider: Provider, url: str) -> bool:
    if not provider.matches(url):
        return False
    key = provider.key
    if key in {"carmax", "carvana", "lithia"}:
        selected = retail_address(cast(RetailSource, key), url)
        return selected is not None and selected.role == "inventory"
    if key in _MARKETPLACES:
        result = address(key, url)
        return result is not None and result.listing_id is None
    return False


def inventory_url(url: str, families: tuple[Provider, ...]) -> bool:
    return any(_inventory(provider, url) for provider in families)


@dataclass(frozen=True, slots=True)
class _Observed:
    year: int
    miles: tuple[Decimal, Decimal]
    prices: frozenset[Decimal]
    platforms: frozenset[str]
    refs: tuple[Ref, ...]


def _observed(row: Row) -> _Observed | None:
    if row.kind != "listing" or sale_state(row) not in {None, "active"}:
        return None
    if claims(row, "unchecked_bound") or uncertain_odometer(row):
        return None
    year = numeric(row, "year")
    miles = [mileage_interval(c) for c in claims(row, "miles")]
    known = [m for m in miles if m is not None]
    if year is None or year < 1886 or year != int(year) or not known or len(known) != len(miles):
        return None
    low, high = max(m[0] for m in known), min(m[1] for m in known)
    if low > high:
        return None
    asks = frozenset(
        amount
        for item in claims(row, "ask_usd")
        if (amount := price(row.model_copy(update={"claims": (item,)}))) is not None
    )
    if not asks:
        return None
    direct = {ref.source for ref in row.refs if ref.source != "autotempest"}
    platforms = {re.sub(r"[^a-z0-9]", "", name) for name in direct | labels(row, "origin_platform")}
    return _Observed(
        int(year), (low, high), asks, frozenset(platforms or {"autotempest"}), row.refs
    )


def _urls(row: Row) -> frozenset[str]:
    return frozenset(str(c.value).rstrip("/") for c in claims(row, "listing_url"))


def _groups(rows: tuple[Row, ...]) -> list[list[_Observed]]:
    url_vins: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if vin := identity(row, checksum=False):
            for url in _urls(row):
                url_vins[url].add(vin)

    grouped: dict[str, list[_Observed]] = defaultdict(list)
    for row in rows:
        urls = _urls(row)
        if not urls or (observation := _observed(row)) is None:
            continue
        vins = {vin for url in urls for vin in url_vins[url]} | {
            vin for value in labels(row, "vin") if (vin := normalize_vin(value))
        }
        if len(vins) > 1:
            continue  # An inconsistent listing identity cannot represent a car.
        key = next(iter(vins)) if vins else min(urls)
        grouped[key].append(observation)
    return list(grouped.values())


def _listing(group: list[_Observed]) -> Listing | None:
    years = {item.year for item in group}
    low, high = max(item.miles[0] for item in group), min(item.miles[1] for item in group)
    if len(years) != 1 or low > high:
        return None
    asks = {amount for item in group for amount in item.prices}
    # Take one value per car. Distinct observed cash asks get equal weight within its VIN.
    return Listing(model_year=years.pop(), mileage=int((low + high) / 2), asking_price=median(asks))


def _sample(
    rows: tuple[Row, ...],
) -> tuple[tuple[Listing, ...], tuple[str, ...], tuple[Ref, ...]]:
    pairs = [(listing, group) for group in _groups(rows) if (listing := _listing(group))]
    relevant = set(typical_mileage_sample(listing for listing, _ in pairs))
    groups = [group for listing, group in pairs if listing in relevant]
    observations = [item for group in groups for item in group]
    platforms = tuple(sorted({name for item in observations for name in item.platforms}))
    refs = tuple(
        dict.fromkeys(
            ref.model_copy(update={"locator": "Used inventory search"})
            for item in observations
            for ref in item.refs
        )
    )
    return tuple(listing for listing, _ in pairs if listing in relevant), platforms, refs


def _inventory_sources(q: CarQuery, families: tuple[Provider, ...]) -> tuple[Provider, ...]:
    return tuple(
        _InventoryOnly(
            CARMAX if provider.key == "carmax" else provider,
            next((url for url in q.urls or () if _inventory(provider, url)), None),
        )
        for provider in families
    )


async def market_curve(
    q: CarQuery,
    vehicle: Vehicle,
    read: Read,
    *,
    families: tuple[Provider, ...],
    year: int,
    horizon: int = 5,
) -> Market:
    """Asking prices for the model; horizon is the projection length in years."""
    if vehicle.year > year:
        return Market()
    split = variant_split(vehicle.model)
    # A variant's level needs its own rows on the base pages. Model years the projection never
    # reaches crowd them off the page: 7 hybrids among 202 CR-V rows for 2012-2022 (2026-11-26).
    first = max(1886, vehicle.year - (horizon + 1 if split else 10))
    radius = (q.radius_mi or _ZIP_RADIUS) if q.zip else None
    asked = CarQuery(
        kind="listings",
        market="used",
        make=vehicle.make,
        model=vehicle.model,
        years=(first, vehicle.year),
        zip=q.zip,
        place=q.place,
        radius_mi=radius,
    )
    # A variant reads the base model: its fit gives the slope, the variant rows the level.
    query = asked.model_copy(update={"model": split[0]}) if split else asked
    report = await research(query, read, families=_inventory_sources(q, families))
    shown = tuple(r for r in report.rows if for_vehicle(asked, r)) if split else report.rows
    sampled, platforms, citations = _sample(shown)
    training = _training(report.rows)
    points = tuple(point for _, point in training)
    fit = fit_market_model(points)
    scope = (
        f"{radius:,} mi from ZIP {q.zip}, checked distances"
        if q.zip and radius is not None
        else "U.S. publisher coverage (Dallas 3,000-mi request for ZIP-only sites)"
    )
    return Market(
        curve=depreciation_curve(sampled, as_of_year=year) if sampled else None,
        sources=citations,
        coverage=report.coverage,
        platforms=platforms,
        scope=scope,
        fit=fit,
        fit_sources=tuple(
            {
                (ref.source, ref.url, ref.read_at): ref for row, _ in training for ref in row.refs
            }.values()
        ),
        points=points,
        variant=variant_fit(
            vehicle.model, fit, tuple(p for _, p in _training(shown)), q.trim, year
        ),
    )


def _training(rows: tuple[Row, ...]) -> tuple[tuple[Row, MarketPoint], ...]:
    return tuple(
        (row, point)
        for row in rows
        if not claims(row, "unchecked_bound") and (point := market_point(row, price(row)))
    )


def depreciation_row(
    market: Market,
    vehicle: Vehicle,
    years: int,
    *,
    odometer_miles: int | None = None,
    trim: str | None = None,
    miles_per_year: int = 12_000,
) -> tuple[CostLine | None, str | None]:
    """The depreciation line, or for a variant label the few words saying why there is none."""
    terms = Terms(years, odometer_miles, trim, miles_per_year)
    if market.variant is None:
        return _plain_depreciation(market, vehicle, terms), None
    # Never the plain base-model figure: the slope is shifted to the variant's level.
    found = variant_line(market.fit, market.fit_sources, market.variant, vehicle, terms)
    return (found, None) if isinstance(found, CostLine) else (None, found)


def depreciation_cost(
    market: Market,
    vehicle: Vehicle,
    years: int,
    *,
    odometer_miles: int | None = None,
    trim: str | None = None,
    miles_per_year: int = 12_000,
) -> CostLine | None:
    line, _ = depreciation_row(
        market,
        vehicle,
        years,
        odometer_miles=odometer_miles,
        trim=trim,
        miles_per_year=miles_per_year,
    )
    return line


def _plain_depreciation(market: Market, vehicle: Vehicle, terms: Terms) -> CostLine | None:
    years = terms.years
    if market.fit and market.curve:
        current = terms.current(vehicle, market.curve.as_of_year)
        estimate = project_depreciation(
            market.fit,
            vehicle.year,
            current,
            terms.trim,
            years=years,
            miles_per_year=terms.miles_per_year,
        )
        if estimate and market.fit_sources:
            low, high = market.fit.year_bounds
            # A CR-V asked with trim Hybrid AWD is fitted on every CR-V trim (2026-11-26).
            sample = f"Sample: {vehicle.model} cars of all trims, model years {low} to {high}. "
            return projection_line(market.fit_sources, estimate, current, terms, sample)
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
        basis=f"Cohort medians · Age {start} minus age {end} median asks "
        f"(n={before.count}, {after.count}). "
        "Estimate from today's asking prices, mixed trims.",
    )
