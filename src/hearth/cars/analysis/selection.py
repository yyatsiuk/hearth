"""Row-bound selection and conservative vehicle and event grouping."""

from collections import Counter
from collections.abc import Callable
from decimal import Decimal

from hearth.cars.contracts import CarQuery, Claim, Row

from .evidence import (
    amount_field,
    claims,
    combine,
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
    groups: dict[str | tuple[int, str], list[Row]] = {}
    for index, row in enumerate(rows):
        vin = identity(row) if row.kind == "listing" and sale_state(row) == "active" else None
        groups.setdefault(vin or (index, row.key), []).append(row)
    return tuple(
        combine(tuple(group), key=f"vin/{key}" if isinstance(key, str) else None)
        for key, group in groups.items()
    )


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


def history_subject(q: CarQuery, rows: tuple[Row, ...], excluded: Counter[str]) -> tuple[Row, ...]:
    """Keep a description-level index only when it can be bound to the supplied subject."""
    if q.vin or (q.make and q.model) or not q.urls or len(rows) <= 1:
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
