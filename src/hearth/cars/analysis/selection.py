"""Row-bound selection and conservative vehicle and event grouping."""

from collections import Counter
from collections.abc import Callable
from decimal import Decimal

from hearth.cars.contracts import CarQuery, Claim, Ref, Report, Row
from hearth.cars.geo import city_distance_mi

from .evidence import (
    amount_field,
    claims,
    combine,
    compatible_identity,
    event_date,
    identity,
    in_origin,
    is_vehicle,
    label,
    labels,
    mileage_interval,
    norm,
    number,
    numeric,
    refs,
    sale_state,
    uncertain_odometer,
    us_location,
)

REASONS = (
    "identity",
    "sale state",
    "geographic scope",
    "active filters",
    "incompatible price basis",
    "duplicate",
)
_NON_CASH = ("monthly", "per month", "/mo", "down payment", "finance only", "with financing")


def in_bounds(value: Decimal, bounds: tuple[int | None, int | None]) -> bool:
    low, high = bounds
    return (low is None or value >= low) and (high is None or value <= high)


def miles_match(row: Row, bounds: tuple[int | None, int | None]) -> bool:
    mileage = claims(row, "miles")
    if not mileage or uncertain_odometer(row):
        return False
    for claim in mileage:
        interval = mileage_interval(claim)
        if interval is None or not all(in_bounds(edge, bounds) for edge in interval):
            return False
    return True


def _listing_amount_field(row: Row) -> str:
    if row.kind == "lot" and sale_state(row) == "ended":
        return "high_bid_usd"
    return amount_field(row)


def price(row: Row, *, listing: bool = False) -> Decimal | None:
    field = _listing_amount_field(row) if listing else amount_field(row)
    observations = claims(row, field)
    if any(any(token in norm(c.qualifier or "") for token in _NON_CASH) for c in observations):
        return None
    value = numeric(row, field, "USD")
    if value is None or value < 0 or (value == 0 and field != "current_bid_usd"):
        return None
    return value


def _auction_listing(q: CarQuery, row: Row) -> bool:
    return q.kind == "listings" and row.kind == "lot"


def _auction_geography(q: CarQuery, row: Row) -> bool | None:
    if q.zip is None or in_origin(row, q.zip, q.radius_mi):
        return True
    if labels(row, "country") and not us_location(row):
        return False
    if q.radius_mi is None:
        physical = labels(row, "location_zip") or labels(row, "vehicle_zip")
        return False if physical and q.zip not in physical else None
    if labels(row, "origin_zip") == {q.zip}:
        distances = [
            number(c, "mi")
            for c in claims(row, "distance_mi")
            if not any(t in norm(c.qualifier or "") for t in ("delivery", "shipping", "ship to"))
        ]
        if distances and all(d is not None and d > q.radius_mi for d in distances):
            return False
    return None


def unchecked_auction_origin(q: CarQuery, row: Row) -> Row:
    if not _auction_listing(q, row) or q.zip is None or _auction_geography(q, row) is not None:
        return row
    bound = f"{q.radius_mi} mi from {q.zip}" if q.radius_mi else f"ZIP {q.zip}"
    flag = Claim(field="unchecked_bound", value=bound, unit=None, refs=row.refs)
    return row.model_copy(update={"claims": (*row.claims, flag)})


def _model_matches(row: Row, q: CarQuery, *, strict: bool) -> bool:
    for field, expected in (("make", q.make), ("model", q.model)):
        values = labels(row, field)
        if field == "model" and q.kind == "facts" and q.effective_topic == "economy":
            # FuelEconomy.gov includes drivetrain in some model option labels.
            values = frozenset(
                base if suffix in {"awd", "fwd", "rwd", "4wd", "2wd"} else value
                for value in values
                for base, _, suffix in (value.rpartition(" "),)
            )
        if expected is not None and (strict or values) and values != {norm(expected)}:
            return False
    if q.years is not None and (strict or claims(row, "year")):
        year = numeric(row, "year")
        if year is None or not in_bounds(year, q.years):
            return False
    return True


def _market_matches(q: CarQuery, row: Row) -> bool:
    market = q.effective_market
    channel = label(row, "market")
    condition = label(row, "condition")
    if channel in {"used", "new", "enthusiast", "salvage"}:
        return market is None or channel == market
    if row.kind == "lot":
        if market in {"new", "used"}:
            return False
        if market in {"enthusiast", "salvage"} and row.refs:
            salvage = row.refs[0].source in {
                "copart",
                "iaa",
                "bidcars",
                "autoauctionhistory",
                "statvin",
                "bidfax",
                "bidhistory",
                "salvagesale",
                "salvagebid",
                "abetter",
            }
            return (market == "salvage") == salvage
    if market in {"used", "new"}:
        return condition == market or (market == "used" and condition in {"cpo", "certified used"})
    if market in {"enthusiast", "salvage"}:
        return market == "enthusiast" and any(ref.source == "hemmings" for ref in row.refs)
    return True


def _same_trim(row: Row, expected: str) -> bool:
    if labels(row, "trim") == {norm(expected)}:
        return True
    # A base trim plus a verified transmission can establish the composed trim selector.
    trim = label(row, "trim")
    transmission = label(row, "transmission")
    return (
        trim is not None and transmission is not None and f"{trim} {transmission}" == norm(expected)
    )


def exclusion(q: CarQuery, row: Row, *, identify_vin: bool = True) -> str | None:
    vehicle = is_vehicle(row)
    filtered = q.kind == "listings" or q.effective_topic == "median"
    row_vin = identity(row, checksum=False)
    if (
        (q.kind in {"listings", "compare"} and not vehicle)
        or not _model_matches(row, q, strict=vehicle and filtered)
        or (identify_vin and q.vin and (vehicle or claims(row, "vin")) and row_vin != q.vin)
    ):
        return "identity"
    state = q.effective_state or ("active" if q.effective_topic == "median" else None)
    auction = _auction_listing(q, row)
    observed_state = sale_state(row)
    bid_result = auction and state == "sold" and observed_state == "ended"
    if state is not None and vehicle and observed_state != state and not bid_result:
        return "sale state"
    strict_geography = not auction and (
        (vehicle and (filtered or q.zip is not None) and not us_location(row))
        or (q.zip is not None and vehicle and not in_origin(row, q.zip, q.radius_mi))
    )
    if strict_geography or (auction and _auction_geography(q, row) is False):
        return "geographic scope"
    if not vehicle and q.effective_topic == "incentives" and q.zip is not None:
        zips = labels(row, "zip") | labels(row, "origin_zip")
        if zips and zips != {q.zip}:
            return "geographic scope"
    return _constraint_reason(q, row, state)


def _constraint_reason(q: CarQuery, row: Row, state: str | None) -> str | None:
    vehicle = is_vehicle(row)
    auction = _auction_listing(q, row)
    if q.trim and (vehicle or claims(row, "trim")) and not _same_trim(row, q.trim):
        return "active filters"
    if vehicle and (not _market_matches(q, row) or (q.miles and not miles_match(row, q.miles))):
        return "active filters"
    if vehicle and (
        auction or q.price_usd is not None or q.effective_topic == "median" or state == "sold"
    ):
        amount = price(row, listing=auction)
        if amount is None:
            return "incompatible price basis"
        if q.price_usd is not None and not in_bounds(amount, q.price_usd):
            return "active filters"
    if auction and not claims(row, "listing_url"):
        return "identity"
    return None


def _stable_key(row: Row) -> tuple[str, str, str, str | None, object]:
    source = row.refs[0].source if row.refs else ""
    # A publisher can reuse a lot number for a relisted event.
    event = (
        (event_date(row), sale_state(row)) if row.kind == "lot" or claims(row, "lot_id") else None
    )
    return source, row.key, row.kind, identity(row, checksum=False), event


def stable_rows(rows: tuple[Row, ...]) -> tuple[tuple[Row, ...], dict[Row, int]]:
    groups: dict[tuple[str, str, str, str | None, object], list[Row]] = {}
    for row in rows:
        groups.setdefault(_stable_key(row), []).append(row)

    # When only the VIN is absent, a unique matching publisher ID and event can bind
    # an index card to its detail. Multiple competing VINs stay separate observations.
    known: dict[tuple[str, str, str, object], list[tuple[str, str, str, str | None, object]]] = {}
    for key in groups:
        source, row_key, kind, vin, event = key
        if vin:
            known.setdefault((source, row_key, kind, event), []).append(key)
    for key in tuple(groups):
        source, row_key, kind, vin, event = key
        matches = known.get((source, row_key, kind, event), [])
        if vin is None and len(matches) == 1 and not any(claims(r, "vin") for r in groups[key]):
            groups[matches[0]].extend(groups.pop(key))

    combined = tuple(combine(tuple(group)) for group in groups.values())
    duplicates = {row: len(group) - 1 for row, group in zip(combined, groups.values(), strict=True)}
    return combined, duplicates


def choose(
    rows: tuple[Row, ...],
    duplicates: dict[Row, int],
    reason_for: Callable[[Row], str | None],
    excluded: Counter[str],
) -> tuple[Row, ...]:
    selected: list[Row] = []
    for row in rows:
        repeats = duplicates.get(row, 0)
        if (reason := reason_for(row)) is not None:
            excluded[reason] += 1 + repeats
        else:
            selected.append(row)
            excluded["duplicate"] += repeats
    return tuple(selected)


def by_vin(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    groups: dict[str, list[Row]] = {}
    for row in rows:
        if row.kind == "listing" and sale_state(row) == "active" and (vin := identity(row)):
            groups.setdefault(vin, []).append(row)
    joined: set[str] = set()
    result: list[Row] = []
    for row in rows:
        vin = identity(row)
        group = groups.get(vin or "", [])
        if row not in group or not compatible_identity(group):
            result.append(row)
        elif vin and vin not in joined:
            result.append(combine(tuple(group), key=f"vin/{vin}"))
            joined.add(vin)
    return tuple(result)


def requested_order(q: CarQuery, row: Row) -> int:
    urls = q.urls or ()
    return next((i for i, url in enumerate(urls) if any(r.url == url for r in row.refs)), len(urls))


def listing_order(row: Row) -> tuple[bool, str, bool, Decimal, str, str]:
    amount = price(row, listing=True)
    return (
        bool(claims(row, "unchecked_bound")),
        _listing_amount_field(row) if amount is not None else "~",
        amount is None,
        amount or Decimal(0),
        row.refs[0].source if row.refs else "",
        row.key,
    )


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
        and not any(token in norm(c.qualifier or "") for token in _NON_CASH)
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
        result = True if _same_trim(row, q.trim) else None if not observed or partial else False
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


def _retail_groups(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    groups: dict[str, list[Row]] = {}
    separate: list[Row] = []
    for row in rows:
        if vin := identity(row):
            groups.setdefault(vin, []).append(row)
        else:
            separate.append(row)
    for vin, group in groups.items():
        vehicles = {(numeric(r, "year"), label(r, "make"), label(r, "model")) for r in group}
        if len(group) > 1 and len(vehicles) == 1 and all(next(iter(vehicles))):
            separate.append(combine(tuple(group), key=f"vin/{vin}"))
        else:
            separate.extend(group)
    return tuple(separate)


def retail_listing_view(q: CarQuery, report: Report) -> Report:
    """Check and order active retail offers before the visible row limit is applied."""
    excluded = Counter(dict(report.excluded))
    candidates = tuple(
        checked for row in report.rows if (checked := _check_listing(q, row, excluded)) is not None
    )
    original = set(candidates)
    selected = tuple(
        checked
        for row in _retail_groups(candidates)
        if (checked := (row if row in original else _check_listing(q, row, excluded))) is not None
    )
    rows = tuple(sorted(selected, key=lambda row: _retail_sort_key(q, row)))
    return report.model_copy(
        update={
            "rows": rows,
            "eligible": len(rows),
            "shown": min(report.shown, len(rows)),
            "excluded": tuple(excluded.items()),
            "sources": refs(rows),
        }
    )


def history_subject(q: CarQuery, rows: tuple[Row, ...], excluded: Counter[str]) -> tuple[Row, ...]:
    """Keep a description-level index only when it can be bound to the supplied subject."""
    if q.vin or (q.make and q.model) or not q.urls:
        return rows
    subject_url = q.urls[0]
    anchors = tuple(row for row in rows if any(ref.url == subject_url for ref in row.refs))
    if len(anchors) != 1:
        excluded["identity"] += len(rows)
        return ()
    subject = anchors[0]
    vin = identity(subject)
    selected = tuple(
        row
        for row in rows
        if row == subject
        or (
            bool(vin)
            and identity(row) == vin
            and row.kind == subject.kind
            and (row.kind == "listing" or event_date(row) == event_date(subject))
        )
    )
    excluded["identity"] += len(rows) - len(selected)
    return selected


def comparison_subjects(
    q: CarQuery, rows: tuple[Row, ...], excluded: Counter[str]
) -> tuple[Row, ...]:
    if not q.urls or q.vin:
        return rows
    ambiguous = {
        url
        for url in q.urls
        if len(by_vin(tuple(row for row in rows if any(r.url == url for r in row.refs)))) > 1
    }
    kept = tuple(row for row in rows if not any(r.url in ambiguous for r in row.refs))
    excluded["identity"] += len(rows) - len(kept)
    return kept
