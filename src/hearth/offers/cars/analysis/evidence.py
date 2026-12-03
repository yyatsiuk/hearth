"""Read normalized observations without filling missing fields."""

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Literal

from hearth.offers.cars.contracts import Claim, Ref, Row
from hearth.offers.cars.vin import join_vin, normalize_vin

PRICE_FIELDS = ("ask_usd", "current_bid_usd", "sold_price_usd")
_STATE_CODES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN "
    "MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
)
_US_CITY = re.compile(rf"[^,]+,\s*(?:{'|'.join(_STATE_CODES.split())})(?:,\s*(?:USA|US))?$", re.I)
_ROUNDED = re.compile(r"\b(\d+)(?:\.(\d+))?\s*k\b", re.I)


def norm(value: str) -> str:
    return " ".join(value.casefold().split())


def claims(row: Row, field: str) -> tuple[Claim, ...]:
    return tuple(item for item in row.claims if item.field == field)


def is_vehicle(row: Row) -> bool:
    return row.kind in {"listing", "lot"} or (
        row.kind == "record" and bool(claims(row, "lot_id") and claims(row, "venue"))
    )


def labels(row: Row, field: str) -> frozenset[str]:
    return frozenset(norm(c.value) for c in claims(row, field) if isinstance(c.value, str))


def label(row: Row, field: str) -> str | None:
    values = labels(row, field)
    return next(iter(values)) if len(values) == 1 else None


def number(claim: Claim, unit: str | None = None) -> Decimal | None:
    if unit is not None and claim.unit != unit:
        return None
    if type(claim.value) in (int, Decimal):
        return Decimal(claim.value)
    return None


def numeric(row: Row, field: str, unit: str | None = None) -> Decimal | None:
    values = {number(c, unit) for c in claims(row, field)}
    return next(iter(values)) if len(values) == 1 else None


def refs(rows: Iterable[Row]) -> tuple[Ref, ...]:
    return tuple(
        dict.fromkeys(
            item for row in rows for item in (*row.refs, *(r for c in row.claims for r in c.refs))
        )
    )


def identity(row: Row, *, checksum: bool = True) -> str | None:
    values = labels(row, "vin")
    if len(values) == 1:
        return (join_vin if checksum else normalize_vin)(next(iter(values)))
    return None


def compatible_identity(rows: Iterable[Row]) -> bool:
    group = tuple(rows)
    return all(
        len(
            {
                claim.value if name == "year" else norm(str(claim.value))
                for row in group
                for claim in claims(row, name)
            }
        )
        <= 1
        for name in ("year", "make", "model")
    )


def combine(rows: tuple[Row, ...], *, key: str | None = None) -> Row:
    return Row(
        key=key or rows[0].key,
        kind=rows[0].kind,
        refs=tuple(dict.fromkeys(ref for row in rows for ref in row.refs)),
        claims=tuple(dict.fromkeys(c for row in rows for c in row.claims)),
    )


def event_date(row: Row) -> date | None:
    for field in ("event_date", "filed_date", "opened_on", "published_on"):
        value = label(row, field)
        if value:
            try:
                return date.fromisoformat(value)
            except ValueError:
                continue
    return None


def sale_state(row: Row) -> str | None:
    observations = labels(row, "auction_state") | labels(row, "sale_state")
    active = {"active", "live", "open", "upcoming", "scheduled"}
    sold = {"sold", "sold for", "completed sale"}
    ended = {"ended", "closed", "bid to", "unsold", "reserve not met", "archived"}
    if observations:
        if observations <= active:
            return "active"
        if observations <= sold:
            return "sold"
        if observations <= ended:
            return "ended"
        return None
    # A parser populates sold_price_usd only from an explicit completed sale.
    if claims(row, "sold_price_usd"):
        return "sold"
    return "active" if row.kind == "listing" else None


def amount_field(row: Row) -> str:
    if sale_state(row) == "sold":
        return "sold_price_usd"
    if row.kind == "lot" and sale_state(row) == "active":
        return "current_bid_usd"
    return "ask_usd"


def us_location(row: Row) -> bool:
    country = labels(row, "country")
    if country:
        return country <= {"us", "usa", "united states", "united states of america"}
    locations = labels(row, "location")
    return bool(locations) and all(_US_CITY.fullmatch(place) for place in locations)


def in_origin(row: Row, zip_code: str, radius: int | None) -> bool:
    origins = labels(row, "origin_zip")
    physical = labels(row, "location_zip") or labels(row, "vehicle_zip")
    if radius is None:
        return origins == {zip_code} or physical == {zip_code}
    distances = claims(row, "distance_mi")
    if origins != {zip_code} or not distances:
        return False
    # Delivery distance and text from a wrong origin cannot establish physical scope.
    for distance in distances:
        value = number(distance, "mi")
        qualifier = norm(distance.qualifier or "")
        if (
            value is None
            or not 0 <= value <= radius
            or any(
                word in qualifier for word in ("delivery", "shipping", "ship to", "beyond radius")
            )
        ):
            return False
        if not any(
            set(distance.refs).intersection(origin.refs)
            or any(
                (a.source, a.url, a.read_at) == (b.source, b.url, b.read_at)
                for a in distance.refs
                for b in origin.refs
            )
            for origin in claims(row, "origin_zip")
        ):
            return False
    return True


def mileage_interval(claim: Claim) -> tuple[Decimal, Decimal] | None:
    value = number(claim, "mi")
    if value is None or value < 0:
        return None
    qualifier = norm(claim.qualifier or "")
    if any(
        token in qualifier
        for token in (
            "not actual",
            "exempt",
            "unknown",
            "tmu",
            "exceeds mechanical limits",
            "rollover",
        )
    ):
        return None
    if rounded := _ROUNDED.search(qualifier):
        # A K token could be rounded or truncated by a publisher. Bound both displays.
        step = Decimal(1000).scaleb(-len(rounded[2] or ""))
        reported = Decimal(f"{rounded[1]}.{rounded[2] or '0'}") * 1000
        if reported != value:
            return None
        return max(Decimal(0), value - step / 2), value + step
    if any(token in qualifier for token in ("rounded", "approx", "estimated", "indicated")):
        return None
    return value, value


def uncertain_odometer(row: Row) -> bool:
    return any(
        token in item
        for item in labels(row, "odometer_qualifier")
        for token in (
            "not actual",
            "exempt",
            "unknown",
            "tmu",
            "inoperable",
            "exceeds mechanical limits",
            "rollover",
        )
    )


def sourced(
    field: str,
    value: str | int | Decimal,
    evidence: tuple[Ref, ...],
    unit: Literal["USD", "mi", "percent", "count"] | None = None,
    qualifier: str | None = None,
) -> Claim:
    return Claim(field=field, value=value, refs=evidence, unit=unit, qualifier=qualifier)


NON_CASH = ("monthly", "per month", "/mo", "down payment", "finance only", "with financing")


def in_bounds(value: Decimal, bounds: tuple[int | None, int | None]) -> bool:
    low, high = bounds
    return (low is None or value >= low) and (high is None or value <= high)


def listing_amount_field(row: Row) -> str:
    if row.kind == "lot" and sale_state(row) == "ended":
        return "high_bid_usd"
    return amount_field(row)


def price(row: Row, *, listing: bool = False) -> Decimal | None:
    field = listing_amount_field(row) if listing else amount_field(row)
    observations = claims(row, field)
    if any(any(token in norm(c.qualifier or "") for token in NON_CASH) for c in observations):
        return None
    value = numeric(row, field, "USD")
    if value is None or value < 0 or (value == 0 and field != "current_bid_usd"):
        return None
    return value


def same_trim(row: Row, expected: str) -> bool:
    if labels(row, "trim") == {norm(expected)}:
        return True
    # A base trim plus a verified transmission can establish the composed trim selector.
    trim = label(row, "trim")
    transmission = label(row, "transmission")
    return (
        trim is not None and transmission is not None and f"{trim} {transmission}" == norm(expected)
    )


def exact_miles(row: Row) -> int | None:
    intervals = {mileage_interval(c) for c in claims(row, "miles")}
    interval = next(iter(intervals)) if len(intervals) == 1 else None
    if interval is None or interval[0] != interval[1] or uncertain_odometer(row):
        return None
    miles = interval[0]
    return int(miles) if miles == int(miles) else None


def model_year(row: Row) -> int | None:
    year = numeric(row, "year")
    return int(year) if year is not None and year == int(year) else None
