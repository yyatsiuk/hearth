"""Resolve the inputs used by an asking-price verdict."""

from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import (
    CALLER_REF,
    CALLER_SOURCE,
    Batch,
    CarQuery,
    Claim,
    ReadTarget,
    Ref,
    Row,
)

from .evidence import (
    NON_CASH,
    claims,
    exact_miles,
    identity,
    label,
    mileage_interval,
    model_year,
    norm,
    number,
    sale_state,
    sourced,
)
from .subjects import Selector, _direct, _listing_id, _normalized

_LINK_PLATFORMS = {
    "autotrader.com": "autotrader",
    "autolist.com": "autolist",
    "cargurus.com": "cargurus",
    "truecar.com": "truecar",
    "lithia.com": "lithia",
    "carvana.com": "carvana",
    "carmax.com": "carmax",
}


def address_keys(url: str) -> tuple[str, ...]:
    """An exact URL and, for known platforms, the stable publisher listing ID."""
    key = _normalized(url)
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    source = _LINK_PLATFORMS.get(host)
    item = _listing_id(source, url) if source else None
    return (key, f"{source}/{item}") if item else (key,)


def _ask(row: Row) -> Claim | None:
    offers = tuple(
        (amount, c)
        for c in claims(row, "ask_usd")
        if (amount := number(c, "USD")) is not None
        and amount > 0
        and not any(token in norm(c.qualifier or "") for token in NON_CASH)
    )
    return min(offers, key=lambda pair: pair[0])[1] if offers else None


def subject_amount(row: Row) -> Decimal | None:
    ask = _ask(row)
    return number(ask, "USD") if ask is not None else None


def _point(bounds: tuple[int | None, int | None] | None) -> int | None:
    return bounds[0] if bounds and bounds[0] == bounds[1] else None


def _provided(q: CarQuery, *, complete_subject: bool) -> tuple[Claim, ...]:
    ref = Ref(
        source=CALLER_SOURCE, url=CALLER_REF, read_at=datetime.now(UTC), locator="Query arguments"
    )
    values: tuple[tuple[str, str | int | None, str | None], ...] = (
        ("make", q.make, None),
        ("model", q.model, None),
        ("year", _point(q.years), None),
        ("miles", _point(q.miles), "mi"),
        ("trim", q.trim, None),
        ("ask_usd", _point(q.price_usd), "USD"),
    )
    if complete_subject and q.market in {"new", "used"}:
        values = (
            *values,
            ("condition", q.market, None),
        )
    return tuple(
        Claim.model_validate({"field": field, "value": value, "unit": unit, "refs": (ref,)})
        for field, value, unit in values
        if value is not None and (field != "ask_usd" or value != 0)
    )


def missing(row: Row) -> tuple[str, ...]:
    return tuple(
        name
        for name, present in (
            ("make", label(row, "make") is not None),
            ("model", label(row, "model") is not None),
            ("model year", model_year(row) is not None),
            ("exact mileage", exact_miles(row) is not None),
            ("asking price", subject_amount(row) is not None),
        )
        if not present
    )


def caller_subject(q: CarQuery) -> Row:
    supplied = _provided(q, complete_subject=True)
    return Row(
        key="caller/subject",
        kind="listing",
        refs=tuple(dict.fromkeys(ref for c in supplied for ref in c.refs)),
        claims=supplied,
    )


def _complete_with_caller(row: Row, q: CarQuery) -> Row:
    fields = {c.field for c in row.claims}
    extra = tuple(c for c in _provided(q, complete_subject=False) if c.field not in fields)
    return row.model_copy(update={"claims": (*row.claims, *extra)})


def _select_row(rows: tuple[Row, ...]) -> Row | None:
    if not rows:
        return None
    vins = {vin for row in rows if (vin := identity(row, checksum=False))}
    configs = {
        (model_year(row), label(row, "make"), label(row, "model"))
        for row in rows
        if model_year(row) is not None and label(row, "make") and label(row, "model")
    }
    if len(vins) > 1 or len(configs) > 1:
        return None
    return min(
        rows,
        key=lambda row: (
            len(missing(row)),
            label(row, "trim") is None,
            subject_amount(row) is None,
            subject_amount(row) or Decimal(0),
        ),
    )


def _match_card(row: Row, keys: set[str], vin: str | None) -> bool:
    if vin and identity(row, checksum=False) == vin:
        return True
    return any(keys.intersection(address_keys(str(c.value))) for c in claims(row, "listing_url"))


def _conflicting_mileage(row: Row) -> bool:
    readings = {
        span[0]
        for claim in claims(row, "miles")
        if (span := mileage_interval(claim)) is not None and span[0] == span[1]
    }
    return len(readings) > 1


def resolve_fair(q: CarQuery, target: ReadTarget | None, batches: tuple[Batch, ...]) -> Row:
    first = q.urls[0] if q.urls else None
    selector = Selector(target, q.vin)
    rows = tuple(
        row
        for batch in batches
        for row in batch.rows
        if row.kind in {"listing", "lot"}
        and (q.vin is None or identity(row, checksum=False) in {None, q.vin})
    )
    direct_rows = tuple(
        row for row in rows if target and target.role != "inventory" and _direct(selector, row)
    )
    detail = _select_row(direct_rows)
    if detail is not None and (detail.kind == "lot" or sale_state(detail) != "active"):
        return detail
    if detail is not None and not missing(detail) and label(detail, "trim"):
        return _with_ask(detail)
    supplied = caller_subject(q)
    if detail is not None and _conflicting_mileage(detail):
        # A matching card repeating one number cannot resolve an explicit contradiction.
        return _with_ask(supplied if not missing(supplied) else detail)
    vin = q.vin or (identity(detail, checksum=False) if detail is not None else None)
    keys = set(address_keys(first)) if first else set()
    card = _select_row(
        tuple(
            row
            for row in rows
            if row not in direct_rows
            and sale_state(row) == "active"
            and _match_card(row, keys, vin)
        )
    )
    if card is not None and not missing(card) and label(card, "trim"):
        return _with_ask(card)
    if not missing(supplied):
        return _with_ask(supplied)
    chosen = _select_row(tuple(row for row in (detail, card) if row is not None))
    return _with_ask(_complete_with_caller(chosen, q) if chosen is not None else supplied)


def _with_ask(row: Row) -> Row:
    if (ask := _ask(row)) is None:
        return row
    ordered = {c.value for c in claims(row, "ask_usd")}
    qualifier = "lowest published cash ask" if len(ordered) > 1 else None
    subject_ask = sourced("subject_ask_usd", ask.value, ask.refs, "USD", qualifier)
    return row.model_copy(update={"claims": (*row.claims, subject_ask)})
