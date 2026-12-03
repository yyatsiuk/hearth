"""Evidence-relative verdicts for explicitly matched comparable vehicles."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median, quantiles

from hearth.offers.cars.contracts import CALLER_SOURCE, CarQuery, Claim, Row

from .asking_fit import money, percent
from .evidence import (
    amount_field,
    claims,
    combine,
    event_date,
    exact_miles,
    identity,
    in_origin,
    is_vehicle,
    label,
    labels,
    refs,
    sale_state,
    sourced,
    us_location,
)
from .flags import red_flags
from .market import (
    Comparable,
    channel,
    class_description,
    comp,
    comparables_area,
    price_terms,
    scope,
    title,
)
from .market_model import Residuals
from .selection import choose, exclusion, in_bounds, miles_match, price

_CONFIG = ("make", "model", "trim", "body", "fuel", "drivetrain", "generation", "condition")


def _configuration(row: Row) -> tuple[str | None, ...]:
    extra = (
        (label(row, "damage") or label(row, "primary_damage"), label(row, "odometer_qualifier"))
        if sale_state(row) == "sold"
        else ()
    )
    return (*(label(row, name) for name in _CONFIG), title(row), channel(row), *extra)


def _year(row: Row) -> int | None:
    values = {c.value for c in claims(row, "year") if type(c.value) is int}
    return next(iter(values)) if len(values) == 1 else None


def _subject(q: CarQuery, vehicles: tuple[Row, ...]) -> tuple[Row, ...]:
    first = q.urls[0] if q.urls else None
    anchors = tuple(
        row
        for row in vehicles
        if (
            (q.vin is None or identity(row, checksum=False) == q.vin)
            and (first is None or any(r.url == first for r in row.refs))
        )
    )
    if not anchors or (len(anchors) > 1 and any(r.kind == "lot" for r in anchors)):
        return ()
    vins = {identity(row) for row in anchors}
    if len(vins) != 1 or (None in vins and len(anchors) > 1):
        return ()
    vin = next(iter(vins))
    if vin and anchors[0].kind == "listing":
        return (
            *anchors,
            *(
                row
                for row in vehicles
                if row not in anchors
                and row.kind == "listing"
                and identity(row) == vin
                and sale_state(row) == "active"
            ),
        )
    return anchors


def _missing(q: CarQuery, row: Row) -> tuple[str, ...]:
    missing: list[str] = []
    if identity(row) is None:
        missing.append("checksum-valid subject VIN")
    if exact_miles(row) is None:
        missing.append("one unambiguous subject mileage")
    if (
        q.zip is None
        or q.radius_mi is None
        or not us_location(row)
        or (
            (labels(row, "vehicle_zip") | labels(row, "location_zip")) != {q.zip}
            and not in_origin(row, q.zip, q.radius_mi)
        )
    ):
        missing.append("verified location within the requested ZIP and radius")
    names = (*_CONFIG, "title class", "sale channel", "damage class", "odometer qualifier")
    missing.extend(
        name
        for name, value in zip(names, _configuration(row), strict=False)
        if value in {None, "unknown", "not stated", "unspecified", "unverified", "n/a"}
    )
    if _year(row) is None:
        missing.append("subject model year")
    if price(row) is None:
        missing.append("one comparable subject price")
    if sale_state(row) != "sold" and (
        sale_state(row) != "active" or row.kind != "listing" or channel(row) not in {None, "retail"}
    ):
        missing.append("confirmed sale or active retail ask")
    if sale_state(row) == "active" and not _simultaneous((row,)):
        missing.append("subject observations within one 24-hour window")
    if (reason := exclusion(q, row, identify_vin=False)) not in {None, "geographic scope"}:
        missing.append(f"subject satisfying {reason}")
    if None in price_terms(row):
        missing.append("subject fee and tax basis")
    return tuple(dict.fromkeys(missing))


def _abstain(
    row: Row, reasons: tuple[str, ...], group: tuple[Comparable, ...] | None = None
) -> Row:
    source_refs = refs((row,))
    if not source_refs:
        return row
    verdict = sourced("verdict", "Insufficient evidence", source_refs)
    reason = sourced("verdict_reason", " · ".join(reasons), source_refs)
    evidence = tuple(dict.fromkeys(ref for item in (group or ()) for ref in item.evidence))
    count = len(group or ())
    position = f"Not enough comparables ({count})" if count < 5 else "Insufficient evidence"
    extra = (
        sourced("market_position", position, evidence or source_refs),
        sourced("unique_vehicles", count, evidence or source_refs, "count"),
    )
    return row.model_copy(update={"claims": (*row.claims, verdict, reason, *extra)})


def _window(subject: Comparable, row: Row) -> bool:
    now = max(ref.read_at for ref in subject.evidence)
    if subject.field == "sold_price_usd":
        sold_on = event_date(row)
        return sold_on is not None and now.date() - timedelta(days=180) <= sold_on <= now.date()
    return _simultaneous((subject.row, row))


def _simultaneous(rows: tuple[Row, ...]) -> bool:
    dates = tuple(r.read_at for r in refs(rows) if r.source != CALLER_SOURCE)
    return bool(dates) and max(dates) - min(dates) <= timedelta(hours=24)


def _candidate(q: CarQuery, subject: Comparable, row: Row) -> str | None:
    vin = identity(row)
    if not is_vehicle(row) or not vin or vin == subject.vin:
        return "identity"
    if sale_state(row) != sale_state(subject.row):
        return "sale state"
    if reason := exclusion(q, row, identify_vin=False):
        return reason
    miles = exact_miles(subject.row)
    year, comp_year = _year(subject.row), _year(row)
    assert miles is not None and year is not None
    if (
        _configuration(row) != _configuration(subject.row)
        or comp_year is None
        or not in_bounds(Decimal(comp_year), (year - 1, year + 1))
        or not miles_match(row, (max(0, miles - 15000), miles + 15000))
        or not _window(subject, row)
    ):
        return "active filters"
    if price_terms(row) != price_terms(subject.row) or comp(row) is None:
        return "incompatible price basis"
    return None


def _eligible(
    q: CarQuery, rows: tuple[Row, ...], excluded: Counter[str]
) -> tuple[tuple[Comparable, ...], tuple[Claim, ...]]:
    groups: dict[str, list[Comparable]] = defaultdict(list)
    for row in rows:
        if item := comp(row):
            groups[item.vin].append(item)
    unique: list[Comparable] = []
    conflicts: list[Claim] = []
    for vin, items in groups.items():
        if len({item.amount for item in items}) != 1:
            excluded["incompatible price basis"] += len(items)
            conflicts.extend(
                sourced(
                    "conflicting_quote_usd",
                    item.amount,
                    item.evidence,
                    "USD",
                    f"{item.field} for excluded VIN {vin}",
                )
                for item in items
            )
            continue
        first = items[0]
        if q.price_usd is not None and not in_bounds(first.amount, q.price_usd):
            excluded["active filters"] += len(items)
            continue
        excluded["duplicate"] += len(items) - 1
        if first.field == "sold_price_usd":
            # Separate auction events remain separate, even if they have the same sale price.
            item = max(items, key=lambda item: (event_date(item.row) or date.min, item.row.key))
        else:
            item = comp(combine(tuple(item.row for item in items), key=f"vin/{vin}"))
            assert item is not None
        unique.append(item)
    return tuple(sorted(unique, key=lambda item: (item.amount, item.vin))), tuple(conflicts)


def _verdict(
    q: CarQuery, subject: Comparable, group: tuple[Comparable, ...], *, tiered: bool = False
) -> Row:
    row = subject.row
    middle = median(item.amount for item in group)
    delta = subject.amount - middle
    delta_percent = (100 * delta / middle).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    asks = subject.field == "ask_usd"
    operands = tuple(dict.fromkeys(r for item in group for r in item.evidence))
    evidence = tuple(dict.fromkeys((*subject.evidence, *operands)))
    window = " · concurrent reads within 24 hours" if asks else " · sales in preceding 180 days"
    amounts = tuple(item.amount for item in group)
    lower, _, upper = quantiles(amounts, n=4, method="inclusive")
    residuals = Residuals(
        tuple(
            float(amount / median(amounts[:i] + amounts[i + 1 :]) - 1)
            for i, amount in enumerate(amounts)
        )
    )
    position = residuals.position(float(delta / middle))
    low, high = residuals.middle_half
    method = "Median fallback using cars within one model year" if asks else "Confirmed-sale median"
    derived = (
        sourced("verdict", position, evidence),
        sourced("market_position", position, evidence),
        sourced("market_method", method, operands),
        sourced("market_typical_error_pct", percent(residuals.typical_error), operands, "percent"),
        sourced("market_typical_low_usd", money(float(middle) * (1 + low)), operands, "USD"),
        sourced("market_typical_high_usd", money(float(middle) * (1 + high)), operands, "USD"),
        sourced("sample_q1_usd", lower, operands, "USD"),
        sourced("sample_q3_usd", upper, operands, "USD"),
        sourced("comparison_class", class_description(row), evidence),
        sourced(
            "sample_scope",
            scope(q, group) + window + ("" if tiered else " · year ±1, mileage ±15,000 mi"),
            evidence,
        ),
        sourced("sample_area", comparables_area(q.zip, q.radius_mi), evidence),
        sourced("unique_vehicles", len(group), operands, "count"),
        sourced("sample_median_usd", middle, operands, "USD"),
        sourced("sample_min_usd", group[0].amount, group[0].evidence, "USD"),
        sourced("sample_max_usd", group[-1].amount, group[-1].evidence, "USD"),
        sourced("difference_usd", delta, evidence, "USD", f"{delta:+,} USD versus sample median"),
        sourced(
            "difference_pct",
            delta_percent,
            evidence,
            "percent",
            f"{delta_percent:+} percent versus sample median",
        ),
    )
    return row.model_copy(update={"claims": (*row.claims, *derived)})


def fair_price(
    q: CarQuery,
    rows: tuple[Row, ...],
    duplicates: dict[Row, int],
    excluded: Counter[str],
    *,
    selected: Row | None = None,
) -> tuple[Row, ...]:
    guides = tuple(row for row in rows if row.kind == "guide")
    vehicles = tuple(row for row in rows if is_vehicle(row))
    observations = (selected,) if selected is not None else _subject(q, vehicles)
    if not observations:
        excluded["identity"] += len(vehicles)
        return guides
    vin = identity(observations[0])
    row = combine(
        observations, key=f"vin/{vin}" if vin and observations[0].kind == "listing" else None
    )
    row = red_flags(row, rows)
    excluded["duplicate"] += sum(duplicates.get(item, 0) for item in observations)
    excluded["identity"] += len(observations) - 1  # Subject repeats cannot become comps.
    if (q.market == "salvage" or channel(row) == "salvage") and sale_state(row) != "sold":
        return (
            _abstain(
                row,
                (
                    "Cannot establish a bid ceiling",
                    "Requires comparable repaired value, itemized repairs, auction fees, transport,"
                    " title or inspection costs and a buyer reserve",
                ),
            ),
            *guides,
        )
    pool = tuple(
        item
        for item in vehicles
        if item not in observations and not (selected and item.key == selected.key)
    )
    if missing := _missing(q, row):
        for item in pool:
            if vin is not None and identity(item) == vin:
                reason = "identity"
            else:
                reason = exclusion(q, item, identify_vin=False) or "unverified comparable cohort"
            excluded[reason] += 1 + duplicates.get(item, 0)
        return (_abstain(row, missing), *guides)
    subject = comp(row)
    assert subject is not None
    before_price = q.model_copy(update={"price_usd": None})
    candidates = choose(
        pool, duplicates, lambda item: _candidate(before_price, subject, item), excluded
    )
    group, conflicts = _eligible(q, candidates, excluded)
    row = row.model_copy(update={"claims": (*row.claims, *conflicts)})
    comparable_rows = tuple(item.row for item in group)
    if subject.field == "ask_usd" and not _simultaneous((subject.row, *comparable_rows)):
        return (
            _abstain(row, ("Eligible observations do not fit one 24-hour window",)),
            *comparable_rows,
            *guides,
        )
    if len(group) < 5:
        return (
            _abstain(row, ("Fewer than five distinct eligible comparable VINs",), group),
            *comparable_rows,
            *guides,
        )
    annotated = Comparable(row, subject.vin, subject.amount, amount_field(row), subject.evidence)
    return (_verdict(q, annotated, group), *comparable_rows, *guides)
