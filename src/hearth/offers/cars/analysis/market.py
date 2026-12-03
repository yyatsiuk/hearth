"""Calculate sample prices from one unambiguous price per eligible VIN and cohort."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import CarQuery, Claim, Ref, Row

from .evidence import (
    amount_field,
    claims,
    combine,
    event_date,
    identity,
    is_vehicle,
    label,
    labels,
    norm,
    sale_state,
    sourced,
)
from .selection import choose, exclusion, in_bounds, miles_match, price


@dataclass(frozen=True, slots=True)
class Comparable:
    row: Row
    vin: str
    amount: Decimal
    field: str
    evidence: tuple[Ref, ...]


def comp(row: Row) -> Comparable | None:
    vin = identity(row)
    amount = price(row)
    if vin is None or amount is None:
        return None
    field = amount_field(row)
    evidence = tuple(
        dict.fromkeys(ref for c in (*claims(row, "vin"), *claims(row, field)) for ref in c.refs)
    )
    return Comparable(row, vin, amount, field, evidence)


def price_terms(row: Row) -> tuple[str | None, str | None]:
    field = amount_field(row)
    observations = claims(row, field)
    reads = {(r.source, r.url, r.read_at) for c in observations for r in c.refs}

    def term(name: str) -> str | None:
        matches = {
            norm(c.value)
            for c in claims(row, name)
            if isinstance(c.value, str)
            and (
                (
                    c.qualifier == field
                    and any((r.source, r.url, r.read_at) in reads for r in c.refs)
                )
                or any(set(c.refs).intersection(p.refs) for p in observations)
            )
        }
        return " / ".join(sorted(matches)) or None

    return term("fee_basis"), term("tax_basis")


def title(row: Row) -> str | None:
    value = label(row, "title_label")
    if value in {"clean", "clean title", "clear", "clear title"}:
        return "clean"
    return value


def channel(row: Row) -> str | None:
    seller = label(row, "seller_type")
    if row.kind == "lot":
        return label(row, "market") or label(row, "venue") or seller
    if seller in {"dealer", "retailer"}:
        return "retail"
    return seller if seller != "unknown" else None


_COHORT_FIELDS = ("make", "model", "trim", "generation", "body", "fuel", "drivetrain", "condition")


def _cohort(row: Row) -> tuple[str | None, ...]:
    return (
        amount_field(row),
        *(label(row, field) for field in _COHORT_FIELDS),
        title(row),
        channel(row),
        *price_terms(row),
        label(row, "damage") or label(row, "primary_damage") if row.kind == "lot" else None,
        label(row, "odometer_qualifier") if row.kind == "lot" else None,
    )


def class_description(row: Row) -> str:
    basis = {
        "ask_usd": "advertised asks",
        "current_bid_usd": "current bids",
        "sold_price_usd": "confirmed sales",
    }[amount_field(row)]
    identity_fields = ("make", "model", "trim", "generation", "body", "fuel", "drivetrain")
    configuration = " ".join(value for field in identity_fields if (value := label(row, field)))
    fee, tax = price_terms(row)
    return " · ".join(
        part
        for part in (
            basis,
            configuration,
            f"title: {title(row) or 'unknown'}",
            f"condition: {label(row, 'condition') or 'unknown'}",
            f"channel: {channel(row) or 'unknown'}",
            fee or "fees not stated",
            tax or "taxes not stated",
        )
        if part
    )


def comparables_area(zip_code: str | None, radius_mi: int | None) -> str:
    """Where a verdict's comparables came from, in a few words. The same car's expected ask
    differed between a check and a compare whose samples centred on different ZIPs (2026-11-26)."""
    if zip_code is None:
        return "from U.S. listings, no local radius verified"
    if radius_mi is None:
        return f"searched from ZIP {zip_code}, no radius verified"
    return f"within {radius_mi} mi of ZIP {zip_code}"


def scope(q: CarQuery, group: tuple[Comparable, ...]) -> str:
    area = (
        f"origin {q.zip}" if q.zip else "US multi-location sample, including shipping where shown"
    )
    if q.radius_mi is not None:
        area += f", within {q.radius_mi} mi"
    years = f" · years {q.years[0] or 'any'} to {q.years[1] or 'any'}" if q.years else ""
    miles = ""
    if q.miles:
        high = q.miles[1] if q.miles[1] is not None else "unbounded"
        miles = f" · miles {q.miles[0] or 0} to {high}"
    dates = sorted(
        {
            r.read_at.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
            for item in group
            for r in item.evidence
        }
    )
    return f"{area}{years}{miles} · read dates (Pacific) {', '.join(dates)}"


def _selection(q: CarQuery, conflicts: set[str], row: Row) -> str | None:
    if not is_vehicle(row):
        return "identity"
    if not identity(row):
        return "identity"
    reason = exclusion(q, row, identify_vin=False)
    if reason is None and any(
        len(labels(row, field)) > 1 for field in (*_COHORT_FIELDS, "title_label", "seller_type")
    ):
        return "active filters"
    if identity(row) in conflicts and reason in {None, "incompatible price basis"}:
        return "active filters"
    return reason


def _audit_rows(
    q: CarQuery, source_rows: tuple[Row, ...], selected: tuple[Row, ...]
) -> dict[str, list[Row]]:
    audit: dict[str, list[Row]] = defaultdict(list)
    eligible_vins = {identity(row) for row in selected}
    for row in source_rows:
        if (vin := identity(row)) and vin in eligible_vins:
            reason = exclusion(q, row, identify_vin=False)
            # A full VIN binds an additional observation from a complementary listing.
            # It does not make that listing eligible for the cohort's price calculation.
            trim = label(row, "trim")
            if reason is None or (
                reason == "active filters"
                and q.trim
                and trim
                and norm(q.trim).startswith(trim + " ")
                and price(row) is not None
                and (q.price_usd is None or in_bounds(price(row) or Decimal(0), q.price_usd))
                and (q.miles is None or miles_match(row, q.miles))
            ):
                audit[vin].append(row)
    return audit


def _summarize(q: CarQuery, group: tuple[Comparable, ...]) -> tuple[Claim, ...]:
    evidence = tuple(dict.fromkeys(ref for item in group for ref in item.evidence))
    fields = (
        sourced("comparison_class", class_description(group[0].row), evidence),
        sourced("sample_scope", scope(q, group), evidence),
        sourced("sample_area", comparables_area(q.zip, q.radius_mi), evidence),
        sourced("unique_vehicles", len(group), evidence, "count"),
    )
    if len(group) < 3:
        return (*fields, sourced("sample_status", "Fewer than three comparable VINs", evidence))
    return (
        *fields,
        sourced(
            "sample_median_usd",
            median(item.amount for item in group),
            evidence,
            "USD",
            "Observed sample median",
        ),
    )


def _crosses_bounds(q: CarQuery, rows: tuple[Row, ...]) -> set[str]:
    if q.miles is None:
        return set()
    # A different observation on the same verified VIN can disprove the mileage
    # bound even if that observation's base trim lacks a transmission suffix.
    return {
        vin
        for row in rows
        if (vin := identity(row))
        and sale_state(row) == (q.state or "active")
        and sale_state(row) == (q.state or "active")
        and claims(row, "miles")
        and not miles_match(row, q.miles)
    }


def _cohorts(
    q: CarQuery, selected: tuple[Row, ...], excluded: Counter[str]
) -> tuple[dict[tuple[str | None, ...], list[Comparable]], tuple[Claim, ...]]:
    observations: dict[tuple[str | None, ...], dict[str, list[Comparable]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in selected:
        item = comp(row)
        if item is not None:
            observations[_cohort(row)][item.vin].append(item)
    cohorts: dict[tuple[str | None, ...], list[Comparable]] = defaultdict(list)
    conflicts: list[Claim] = []
    for key, vehicles in observations.items():
        for vin, items in vehicles.items():
            if len({item.amount for item in items}) > 1:
                excluded["incompatible price basis"] += len(items)
                for item in items:
                    conflicts.append(
                        sourced(
                            "conflicting_quote_usd",
                            item.amount,
                            item.evidence,
                            "USD",
                            f"{item.field} for excluded VIN {vin}",
                        )
                    )
                continue
            first = items[0]
            if q.price_usd is not None and not in_bounds(first.amount, q.price_usd):
                excluded["active filters"] += len(items)
                continue
            if first.row.kind == "lot":
                # Keep one dated auction event as an operand, without joining distinct events.
                first = max(
                    items, key=lambda item: (event_date(item.row) or date.min, item.row.key)
                )
                evidence = first.evidence
            else:
                evidence = tuple(dict.fromkeys(ref for item in items for ref in item.evidence))
            cohorts[key].append(Comparable(first.row, vin, first.amount, first.field, evidence))
            excluded["duplicate"] += len(items) - 1
    return cohorts, tuple(conflicts)


def market_sample(
    q: CarQuery, rows: tuple[Row, ...], duplicates: dict[Row, int], excluded: Counter[str]
) -> tuple[Row, ...]:
    bad_miles = _crosses_bounds(q, rows)
    before_price = q.model_copy(update={"price_usd": None})
    selected = choose(
        rows, duplicates, lambda row: _selection(before_price, bad_miles, row), excluded
    )
    audit = _audit_rows(q, rows, selected)
    cohorts, conflicts = _cohorts(q, selected, excluded)
    rows_by_vin: dict[str, Row] = {}
    for items in sorted(cohorts.values(), key=lambda group: -len(group)):
        ordered = tuple(sorted(items, key=lambda item: (item.amount, item.vin)))
        summary = _summarize(q, ordered)
        for i, item in enumerate(ordered):
            if item.vin not in rows_by_vin:
                if item.row.kind == "lot":
                    rows_by_vin[item.vin] = item.row
                else:
                    rows_by_vin[item.vin] = combine(
                        tuple(audit.get(item.vin, [item.row])), key=f"vin/{item.vin}"
                    )
            else:
                # One VIN can have separately labelled price bases across sources.
                excluded["duplicate"] += 1
            row = rows_by_vin[item.vin]
            derived = sourced(
                "comparable_price_usd",
                item.amount,
                item.evidence,
                "USD",
                class_description(item.row),
            )
            extra = summary if i == 0 else ()
            rows_by_vin[item.vin] = row.model_copy(
                update={"claims": (*row.claims, derived, *extra)}
            )
    if conflicts and rows_by_vin:
        first = next(iter(rows_by_vin))
        row = rows_by_vin[first]
        rows_by_vin[first] = row.model_copy(update={"claims": (*row.claims, *conflicts)})
    return tuple(rows_by_vin.values())
