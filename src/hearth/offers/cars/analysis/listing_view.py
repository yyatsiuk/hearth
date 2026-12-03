"""Check active listing bounds and order distinct cars before the visible limit."""

from collections import Counter
from collections.abc import Callable
from decimal import Decimal

from hearth.offers.cars.contracts import CarQuery, Claim, Ref, Report, Row
from hearth.offers.cars.geo import city_distance_mi
from hearth.offers.cars.model_variants import model_fits, variant_split

from .asking_fit import PricedListing, group_ask, rate_listings
from .evidence import (
    NON_CASH,
    claims,
    identity,
    in_bounds,
    labels,
    mileage_interval,
    norm,
    number,
    numeric,
    refs,
    same_trim,
    uncertain_odometer,
    us_location,
)
from .offer_identity import ModelKey, joined_offer, name_key, offer_groups


def listing_anchor(row: Row, claim: Claim) -> Ref | None:
    """Bind a field to a card, including when several cards share a source read."""
    for root in row.refs:
        if any(
            (ref.source, ref.url, ref.read_at) == (root.source, root.url, root.read_at)
            and (
                ref.locator == root.locator
                or ref.locator.startswith((root.locator + ";", root.locator + " /"))
            )
            for ref in claim.refs
        ):
            return root
    return None


_DELIVERY = ("delivery", "shipping", "ship to", "pickup")
_CHECKED_DISTANCE = "checked_distance_mi"


def _physical(claim: Claim) -> bool:
    return not any(token in norm(claim.qualifier or "") for token in _DELIVERY)


def _displayed_distances(row: Row, zip_code: str) -> tuple[Claim, ...]:
    origins = tuple((listing_anchor(row, c), c) for c in claims(row, "origin_zip"))
    verified: list[Claim] = []
    for c in claims(row, "distance_mi"):
        if not _physical(c) or (value := number(c, "mi")) is None or value < 0:
            continue
        anchor = listing_anchor(row, c)
        zips = {
            origin.value
            for root, origin in origins
            if (anchor is not None and root == anchor) or set(c.refs).intersection(origin.refs)
        }
        if zips == {zip_code}:
            verified.append(c.model_copy(update={"field": _CHECKED_DISTANCE}))
    return tuple(verified)


def listing_distances(q: CarQuery, row: Row) -> tuple[Claim, ...]:
    if q.zip is None:
        return ()
    displayed = _displayed_distances(row, q.zip)
    with_distance = {listing_anchor(row, c) for c in displayed}
    if len(row.refs) == 1 and displayed:
        return displayed
    with_distance.discard(None)
    estimates = [
        Claim(
            field=_CHECKED_DISTANCE,
            value=Decimal(str(distance)),
            unit="mi",
            refs=c.refs,
            qualifier="city centre",
        )
        for c in claims(row, "location")
        if _physical(c)
        and listing_anchor(row, c) not in with_distance
        and isinstance(c.value, str)
        and (distance := city_distance_mi(q.zip, c.value)) is not None
    ]
    return (*displayed, *estimates)


def _listing_geography(q: CarQuery, row: Row, distances: tuple[Claim, ...]) -> bool | None:
    if labels(row, "country") and not us_location(row):
        return False
    if claims(row, "beyond_requested_radius") and labels(row, "origin_zip") == {q.zip}:
        return False
    if q.radius_mi is None:
        physical = labels(row, "location_zip") or labels(row, "vehicle_zip")
        if physical:
            return True if physical == {q.zip} else False if q.zip not in physical else None
        return True if labels(row, "origin_zip") == {q.zip} else None
    checks = {value <= q.radius_mi for c in distances if (value := number(c, "mi")) is not None}
    return next(iter(checks)) if len(checks) == 1 else None


def _listing_miles(row: Row, bounds: tuple[int | None, int | None]) -> bool | None:
    if uncertain_odometer(row):
        return None
    low, high = bounds
    results: set[bool | None] = set()
    for c in claims(row, "miles"):
        if (interval := mileage_interval(c)) is None:
            results.add(None)
            continue
        first, last = interval
        outside = (low is not None and last < low) or (high is not None and first > high)
        inside = in_bounds(first, bounds) and in_bounds(last, bounds)
        results.add(False if outside else True if inside else None)
    return next(iter(results)) if len(results) == 1 else None


def _listing_prices(row: Row) -> tuple[Decimal, ...]:
    return tuple(
        amount
        for c in claims(row, "ask_usd")
        if (amount := number(c, "USD")) is not None
        and amount > 0
        and not any(token in norm(c.qualifier or "") for token in NON_CASH)
    )


def _listing_checks(
    q: CarQuery, row: Row, distances: tuple[Claim, ...]
) -> tuple[tuple[str, bool | None], ...]:
    checks: list[tuple[str, bool | None]] = []
    if q.miles is not None:
        checks.append(("mileage", _listing_miles(row, q.miles)))
    if q.zip:
        bound = f"{q.radius_mi} mi from {q.zip}" if q.radius_mi is not None else f"ZIP {q.zip}"
        checks.append((bound, _listing_geography(q, row, distances)))
    if q.price_usd is not None:
        prices = {in_bounds(p, q.price_usd) for p in _listing_prices(row)}
        checks.append(("asking price", next(iter(prices)) if len(prices) == 1 else None))
    if q.effective_market in {"new", "used"}:
        states = labels(row, "condition") | labels(row, "market")
        conditions = {state for state in states if state in {"used", "new"}}
        if states & {"cpo", "certified used"}:
            conditions.add("used")
        checks.append(
            ("condition", q.effective_market in conditions if len(conditions) == 1 else None)
        )
    if q.trim is not None:
        observed = labels(row, "trim") - {"unknown"}
        expected = norm(q.trim)
        partial = any(
            value.startswith(expected) or expected.startswith(value) for value in observed
        )
        result = True if same_trim(row, q.trim) else None if not observed or partial else False
        checks.append(("trim", result))
    if q.vin is not None:
        vin = identity(row, checksum=False)
        checks.append(("VIN", vin == q.vin if vin else None))
    return tuple(checks)


def _check_listing(q: CarQuery, row: Row, excluded: Counter[str]) -> Row | None:
    distances = listing_distances(q, row)
    checks = _listing_checks(q, row, distances)
    wrong = next((name for name, result in checks if result is False), None)
    if wrong is not None:
        excluded[f"{wrong} outside bound"] += 1
        return None
    untouched = tuple(
        c for c in row.claims if c.field not in {"unchecked_bound", _CHECKED_DISTANCE}
    )
    flags = tuple(
        Claim(field="unchecked_bound", value=name, unit=None, refs=row.refs)
        for name, result in checks
        if result is None and row.refs
    )
    return row.model_copy(update={"claims": (*untouched, *distances, *flags)})


def _retail_sort_key(q: CarQuery, row: Row) -> tuple[bool, bool, Decimal, Decimal, str]:
    price = min(_listing_prices(row), default=Decimal("Infinity"))
    value: Decimal | None = price
    if q.sort == "value":
        residual = numeric(row, "market_residual_pct", "percent")
        if residual is not None:
            return False, False, residual, price, row.key
        return True, bool(claims(row, "unchecked_bound")), price, price, row.key
    if q.sort == "mileage":
        value = numeric(row, "miles", "mi") if not uncertain_odometer(row) else None
    elif q.sort == "year":
        year = numeric(row, "year")
        value = -year if year is not None else None
    elif q.sort == "distance":
        value = min(
            (
                value
                for c in claims(row, _CHECKED_DISTANCE)
                if (value := number(c, "mi")) is not None
            ),
            default=None,
        )
    return bool(claims(row, "unchecked_bound")), value is None, value or Decimal(0), price, row.key


def retail_cars(
    q: CarQuery,
    candidates: tuple[Row, ...],
    recheck: Callable[[Row], Row | None],
    *,
    training: tuple[Row, ...] | None = None,
) -> tuple[Row, ...]:
    """Join checked offers into cars, check each joined car again, then rate and order them."""
    selected: list[PricedListing] = []
    for group in offer_groups(candidates):
        row = joined_offer(group)
        checked = row if len(group) == 1 else recheck(row)
        if checked is not None:
            selected.append((checked, group_ask(group)))
    sample = tuple((row, group_ask((row,))) for row in training) if training is not None else None
    asked = _variant_model(q)
    # A value search samples the base model's rows for a variant: fit those at the variant's level.
    shows = _shows(q) if asked and training is not None else None
    rated = rate_listings(tuple(selected), sample, asked=asked, variant=shows)
    return tuple(sorted(rated, key=lambda row: _retail_sort_key(q, row)))


def _shows(q: CarQuery) -> Callable[[Row], bool]:
    asked = q.model or ""

    def shows(row: Row) -> bool:
        trims, fuels = labels(row, "trim"), labels(row, "fuel")
        return model_fits(asked, labels(row, "model"), trims, fuels, key=name_key)

    return shows


def _variant_model(q: CarQuery) -> tuple[ModelKey, str] | None:
    # Every row of a variant search shows the variant, whether filed under CR-V or CR-V Hybrid:
    # fit them as one market and name what was fitted.
    if not q.make or not q.model or variant_split(q.model) is None:
        return None
    return (name_key(q.make), name_key(q.model)), norm(f"{q.make} {q.model}")


def retail_listing_view(q: CarQuery, report: Report) -> Report:
    """Check and order active retail offers before the visible row limit is applied."""
    excluded = Counter(dict(report.excluded))
    candidates = tuple(
        checked for row in report.rows if (checked := _check_listing(q, row, excluded)) is not None
    )
    rows = retail_cars(q, candidates, lambda row: _check_listing(q, row, excluded))
    return report.model_copy(
        update={
            "rows": rows,
            "eligible": len(rows),
            "shown": min(q.limit, len(rows)),
            "excluded": tuple(excluded.items()),
            "sources": refs(rows),
        }
    )
