"""Keep complete offers with explicit uncertainty for unchecked shopper filters."""

import re
from collections import Counter, defaultdict, deque
from decimal import Decimal

from hearth.cars.analysis.evidence import (
    claims,
    combine,
    in_origin,
    labels,
    mileage_interval,
    number,
    refs,
    uncertain_odometer,
)
from hearth.cars.analysis.selection import in_bounds
from hearth.cars.contracts import Batch, CarQuery, Claim, Report, Row
from hearth.cars.marketplaces.structured import InventoryDocument
from hearth.cars.vin import join_vin

UNCHECKED = "unchecked_bound"
_PLATFORM = "origin_platform"


def platform(row: Row) -> str:
    name = str(badge[0].value) if (badge := claims(row, _PLATFORM)) else row.refs[0].source
    return _match_name(name)


def _match_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _offer_id(row: Row) -> str | None:
    links = {str(c.value).rstrip("/") for c in claims(row, "listing_url")}
    return links.pop() if len(links) == 1 else None


def _identity(row: Row) -> tuple[str, str, str]:
    years = {number(claim) for claim in claims(row, "year")}
    year = str(next(iter(years))) if len(years) == 1 and None not in years else ""
    make, model = (next(iter(labels(row, field)), "") for field in ("make", "model"))
    return year, make, model


def merge_inventory(batch: Batch, doc: InventoryDocument) -> Batch:
    """Prefer exact structured fields and fill missing values only on the same listing link."""
    visible = {link: row for row in batch.rows if (link := _offer_id(row))}
    structured: list[Row] = []
    for original in doc.inventory:
        row = original
        previous = visible.pop(_offer_id(row) or "", None)
        if previous and _identity(previous) == _identity(row) and _same_vin(previous, row):
            # Lithia's explicitly labelled cash price is distinct from its schema's offer total.
            if row.refs[0].source == "lithia" and claims(previous, "ask_usd"):
                row = _fill(previous, row)
            else:
                row = _fill(row, previous)
        structured.append(row)
    rows = (*structured, *(r for r in batch.rows if _offer_id(r) in visible))
    coverage = tuple(
        c.model_copy(
            update={"status": "partial", "reason": "Read structured inventory and linked cards."}
        )
        if c.status in {"empty", "ok", "partial"}
        else c
        for c in batch.coverage
    )
    return batch.model_copy(update={"rows": rows, "coverage": coverage})


def _same_vin(a: Row, b: Row) -> bool:
    left, right = labels(a, "vin"), labels(b, "vin")
    return not left or not right or left == right


def _fill(row: Row, supplementary: Row) -> Row:
    supplied = {item.field for item in row.claims}
    extra = tuple(item for item in supplementary.claims if item.field not in supplied)
    return row.model_copy(update={"claims": (*row.claims, *extra)})


def _miles(q: CarQuery, row: Row) -> bool | None:
    assert q.miles is not None
    if uncertain_odometer(row):
        return None
    observed = claims(row, "miles")
    intervals = [
        interval for claim in observed if (interval := mileage_interval(claim)) is not None
    ]
    if not intervals or len(intervals) != len(observed):
        return None
    low, high = q.miles
    inside = [in_bounds(lo, q.miles) and in_bounds(hi, q.miles) for lo, hi in intervals]
    outside = [
        (low is not None and hi < low) or (high is not None and lo > high) for lo, hi in intervals
    ]
    return True if all(inside) else False if all(outside) else None


def _geography(q: CarQuery, row: Row) -> bool | None:
    assert q.zip is not None
    if claims(row, "beyond_requested_radius") and labels(row, "origin_zip") == {q.zip}:
        return False
    if in_origin(row, q.zip, q.radius_mi):
        return True
    if q.radius_mi is not None and labels(row, "origin_zip") == {q.zip}:
        ds = [
            n
            for c in claims(row, "distance_mi")
            if (n := number(c, "mi")) is not None
            and not any(
                k in (c.qualifier or "").casefold() for k in ("delivery", "shipping", "ship to")
            )
        ]
        if ds and all(n > q.radius_mi for n in ds):
            return False
    return None


def _known(row: Row, field: str, expected: str) -> bool | None:
    values = {_match_name(value) for value in labels(row, field)}
    wanted = _match_name(expected)
    if not values:
        return None
    if values == {wanted}:
        return True
    if field == "trim" and any(
        value.startswith(wanted) or wanted.startswith(value) for value in values
    ):
        return None
    return False


def _constraints(q: CarQuery, row: Row) -> tuple[tuple[str, bool | None], ...]:
    checks: list[tuple[str, bool | None]] = []
    for field, expected in (("trim", q.trim), ("VIN", q.vin), ("condition", q.effective_market)):
        if expected:
            checks.append((field, _known(row, field.lower(), expected)))
    if q.miles is not None:
        checks.append(("mileage", _miles(q, row)))
    if q.zip:
        checks.append(
            (
                f"{q.radius_mi} mi from {q.zip}" if q.radius_mi else f"ZIP {q.zip}",
                _geography(q, row),
            )
        )
    return tuple(checks)


def _candidate(q: CarQuery, row: Row) -> tuple[str | None, tuple[str, ...]]:  # noqa: PLR0911
    if row.kind != "listing" or not row.refs or not all(_identity(row)):
        return "missing vehicle identity", ()
    for name, expected in (("make", q.make), ("model", q.model)):
        if expected and _known(row, name, expected) is False:
            return f"{name} mismatch", ()
    years = {number(claim, None) for claim in claims(row, "year")}
    if len(years) != 1 or None in years:
        return "ambiguous model year", ()
    year = next(iter(years))
    assert year is not None
    if q.years is not None and not in_bounds(year, q.years):
        return "model year outside bound", ()
    prices = {number(claim, "USD") for claim in claims(row, "ask_usd")}
    if not _offer_id(row) or len(prices) != 1 or None in prices:
        return "missing cash ask or listing link", ()
    price = next(iter(prices))
    assert price is not None
    if price <= 0 or (q.price_usd is not None and not in_bounds(price, q.price_usd)):
        return "asking price outside bound", ()
    checks = _constraints(q, row)
    wrong = next((field for field, result in checks if result is False), None)
    if wrong:
        return f"{wrong} outside bound", ()
    return None, tuple(field for field, result in checks if result is None)


def _groups(rows: list[Row]) -> list[Row]:
    candidates: dict[tuple[str, str, str, str], list[Row]] = defaultdict(list)
    separate: list[Row] = []
    for row in rows:
        vins = labels(row, "vin")
        vin = join_vin(next(iter(vins))) if len(vins) == 1 else None
        if vin:
            candidates[(vin, *_identity(row))].append(row)
        else:
            separate.append(row)
    for (vin, *_), pool in candidates.items():
        # Multiple independent cards on one platform never silently become one card.
        platforms = {platform(row) for row in pool}
        if len(platforms) > 1 and len(platforms) == len(pool):
            separate.append(combine(tuple(pool), key=f"vin/{vin}"))
        else:
            separate.extend(pool)
    return separate


def _order(rows: list[Row]) -> list[Row]:
    groups: dict[str, deque[Row]] = defaultdict(deque)
    for row in sorted(rows, key=lambda r: min(Decimal(str(c.value)) for c in claims(r, "ask_usd"))):
        groups[platform(row)].append(row)
    result: list[Row] = []
    while groups:
        for key in tuple(groups):
            group = groups[key]
            result.append(group.popleft())
            if not group:
                del groups[key]
    return result


def listings(q: CarQuery, batches: tuple[Batch, ...]) -> Report:
    excluded: Counter[str] = Counter()
    found: dict[tuple[str, str], Row] = {}
    for batch in batches:
        for row in batch.rows:
            reason, unchecked = _candidate(q, row)
            if reason:
                excluded[reason] += 1
                continue
            link = _offer_id(row)
            assert link is not None
            key = (platform(row), link)
            if key in found:
                excluded["duplicate offer"] += 1
                continue
            flags = tuple(
                Claim(field=UNCHECKED, value=flag, unit=None, refs=row.refs) for flag in unchecked
            )
            found[key] = row.model_copy(update={"claims": (*row.claims, *flags)})
    rows = _groups(list(found.values()))
    result = (
        *_order([r for r in rows if not claims(r, UNCHECKED)]),
        *_order([r for r in rows if claims(r, UNCHECKED)]),
    )
    return Report(
        rows=result,
        coverage=tuple(dict.fromkeys(c for b in batches for c in b.coverage)),
        eligible=len(result),
        shown=min(q.limit, len(result)),
        excluded=tuple(excluded.items()),
        sources=refs(result),
    )
