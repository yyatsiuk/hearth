"""Render a bounded, attributed view of a normalized car report."""

from collections import Counter
from decimal import Decimal
from hashlib import blake2s

from hearth.cars.analysis.presentation import render_market
from hearth.cars.analysis.selection import listing_anchor
from hearth.cars.contracts import CarQuery, Claim, Ref, Report, Row, _public_url
from hearth.cars.history.display import HistoryReport, render_history
from hearth.cars.marketplaces.summary import refused_names, retail_receipts, source_lines
from hearth.cars.render_evidence import _Citations, _comparison, _coverage_line, _row_lines
from hearth.cars.render_offers import offer_lines
from hearth.cars.render_text import _source, _text, _value
from hearth.document_output import _delimiters

_CARD_FIELDS = (
    ("trim", "trim"),
    ("location", "location"),
    ("distance_mi", "distance"),
    ("seller_type", "seller"),
    ("days_listed", "days listed"),
    ("drop_usd", "price drop"),
    ("deal_label", "deal label"),
    ("vin", "VIN"),
    ("miles", "mileage"),
)
_BOUND_ORDER = {
    name: index
    for index, name in enumerate(("condition", "trim", "VIN", "asking price", "mileage"))
}


def _compact_retail(report: Report, q: CarQuery) -> bool:
    return (
        q.kind == "listings"
        and q.effective_market in {"new", "used"}
        and q.effective_state == "active"
        and (bool(report.rows) or retail_receipts(report))
        and all(
            row.kind == "listing" and {"ask_usd", "listing_url"} <= {c.field for c in row.claims}
            for row in report.rows
        )
    )


def _stated(claim: Claim) -> bool:
    return not isinstance(claim.value, str) or claim.value.strip().casefold() not in {
        "",
        "unknown",
        "not stated",
    }


def _card_fields(row: Row) -> dict[str, list[Claim]]:
    fields: dict[str, list[Claim]] = {}
    for claim in row.claims:
        if _stated(claim):
            fields.setdefault(claim.field, []).append(claim)
    return fields


def _card_source(anchor: Ref, fields: dict[str, list[Claim]], row: Row) -> tuple[str, str]:
    platform = next(
        (_value(c) for c in fields.get("origin_platform", ()) if listing_anchor(row, c) == anchor),
        None,
    )
    via = " via AutoTempest" if platform and anchor.source == "autotempest" else ""
    return platform or _source(anchor.source), via


def _card_prices(row: Row, fields: dict[str, list[Claim]]) -> list[str]:
    offers: dict[str, None] = {}
    for link in fields.get("listing_url", ()):
        if not isinstance(link.value, str) or (anchor := listing_anchor(row, link)) is None:
            continue
        try:
            url = _public_url(link.value)
        except ValueError:
            continue
        prices = dict.fromkeys(
            _value(c) for c in fields.get("ask_usd", ()) if listing_anchor(row, c) == anchor
        )
        if prices:
            name, via = _card_source(anchor, fields, row)
            if any(
                c.value == "delivered" and _card_anchor(row, c) == anchor
                for c in fields.get("fulfillment", ())
            ):
                fee = next(
                    (
                        _value(c)
                        for c in fields.get("delivery_fee_usd", ())
                        if _card_anchor(row, c) == anchor
                    ),
                    None,
                )
                via += f" · delivered ({fee} delivery)" if fee else " · delivered"
            offers[f"[{name} {' / '.join(prices)}](<{url}>){via}"] = None
    return list(offers)


def _card_distances(items: list[Claim]) -> str:
    rendered = (
        f"about {round(c.value):,} mi (city centre)"
        if c.qualifier == "city centre" and isinstance(c.value, (int, Decimal))
        else _value(c)
        for c in items
    )
    return " / ".join(dict.fromkeys(rendered))


def _card_locations(row: Row, locations: list[Claim], distances: list[Claim]) -> str:
    remaining = list(distances)
    places: list[str] = []
    for location in locations:
        root = _card_anchor(row, location)
        related = [
            c
            for c in remaining
            if c.refs == location.refs
            or (root is not None and c.qualifier != "city centre" and _card_anchor(row, c) == root)
        ]
        places.append(", ".join(filter(None, (_value(location), _card_distances(related)))))
        remaining = [c for c in remaining if c not in related]
    if remaining:
        places.append(_card_distances(remaining))
    return " / ".join(dict.fromkeys(places))


def _card_line(row: Row, fields: dict[str, list[Claim]], q: CarQuery) -> str:
    def values(name: str) -> str:
        return " / ".join(dict.fromkeys(_value(c) for c in fields.get(name, ())))

    heading = " ".join(filter(None, map(values, ("year", "make", "model", "trim"))))
    distance_key = "checked_distance_mi" if q.zip else "distance_mi"
    location = _card_locations(row, fields.get("location", []), fields.get(distance_key, []))
    days = " / ".join(
        dict.fromkeys(_value(c).removesuffix(" days") for c in fields.get("days_listed", ()))
    )
    drop, vin = values("drop_usd"), values("vin")
    pieces = (
        heading,
        *_card_prices(row, fields),
        values("miles"),
        location,
        values("seller_type"),
        f"{days} days listed" if days else "",
        f"{drop} drop" if drop else "",
        values("deal_label"),
        f"VIN {vin}" if vin else "",
    )
    return "- " + " · ".join(filter(None, pieces))


def _missing_fields(missing: dict[str, set[str]]) -> str:
    absent = set().union(*missing.values()) if missing else set()
    fields = ", ".join(label for key, label in _CARD_FIELDS if key in absent)
    sources = [name for name, keys in missing.items() if keys]
    # Beyond a pair of publishers the union of omitted fields no longer identifies a source.
    attribution = f" ({', '.join(sources)})" if len(sources) <= 2 else ""
    return f"{fields} not stated on every card{attribution}" if fields else ""


def _card_anchor(row: Row, claim: Claim) -> Ref | None:
    if root := listing_anchor(row, claim):
        return root
    # A structured/visible merge may add claims without adding the visible card's root.
    reads = {(ref.source, ref.url, ref.read_at) for ref in claim.refs}
    candidates = [ref for ref in row.refs if (ref.source, ref.url, ref.read_at) in reads]
    return candidates[0] if len(candidates) == 1 else None


def _retail_lines(rows: tuple[Row, ...], q: CarQuery) -> list[str]:
    checked: list[str] = []
    unchecked: list[str] = []
    unknown: dict[str, None] = {}
    missing: dict[str, set[str]] = {}
    for row in rows:
        fields = _card_fields(row)
        for anchor in row.refs:
            source, _ = _card_source(anchor, fields, row)
            absent = missing.setdefault(source, set())
            absent.update(
                key
                for key, _ in _CARD_FIELDS
                if not any(_card_anchor(row, c) == anchor for c in fields.get(key, ()))
            )
        line = _card_line(row, fields, q)
        flags = fields.get("unchecked_bound", ())
        (unchecked if flags else checked).append(line)
        unknown.update(dict.fromkeys(_value(flag) for flag in flags))
    if unchecked:
        note = " (one or more per car)" if len(unknown) > 1 else ""
        bounds = ", ".join(
            sorted(unknown, key=lambda name: _BOUND_ORDER.get(name, len(_BOUND_ORDER)))
        )
        checked.extend(("Could not be checked against " + bounds + note, *unchecked))
    location_note = ""
    if "location" in missing.get("Lithia", set()):
        missing["Lithia"].difference_update(("location", "distance_mi"))
        location_note = "Lithia: location not on the card"
    legend = [location_note, _missing_fields(missing)]
    if any(
        c.field == "condition" and c.qualifier == "search scope" for r in rows for c in r.claims
    ):
        legend.append("condition from the search scope")
    if any(
        c.field == "ask_usd" and c.qualifier == "USD assumed from the platform"
        for r in rows
        for c in r.claims
    ):
        legend.append("USD assumed from the platform")
    if note := " · ".join(filter(None, legend)):
        checked.append(note)
    return checked


def _header(report: Report, q: CarQuery, shown: int) -> str:
    unit = "records"
    if q.kind == "compare":
        unit = "vehicles"
    elif q.kind == "listings":
        unit = "offers"
    elif q.effective_topic == "median":
        unit = "comparables"
    elif q.effective_topic == "price":
        unit = "offers"
    if _compact_retail(report, q):
        unchecked = sum(any(c.field == "unchecked_bound" for c in r.claims) for r in report.rows)
        grouped = any(row.key.startswith("vin/") for row in report.rows)
        unit = "cars" if grouped else "vehicles"
        price_count = ""
        if grouped:
            offers = sum(len(_card_prices(row, _card_fields(row))) for row in report.rows)
            if offers != report.eligible:
                price_count = f" · {offers:,} price offers"
        refused = refused_names(report)
        return (
            f"Showing {shown:,} of {report.eligible:,} verified {unit}"
            f" · {report.eligible - unchecked:,} in bounds · {unchecked:,} unchecked{price_count}"
            + (f" · {refused} refused" if refused else "")
        )
    header = f"Showing {shown:,} of {report.eligible:,} verified {unit}"
    if q.kind == "compare" and shown == 1:
        reads = {(ref.source, ref.url, ref.read_at) for ref in report.rows[0].refs}
        if len(reads) > 1:
            header += f" · {len(reads)} platform observations"
    return header


def _reply(
    report: Report,
    q: CarQuery,
    shown: int,
    coverage: list[str],
    *,
    clipped: bool,
) -> str:
    cites = _Citations()
    rows = report.rows[:shown]
    if q.kind == "listings" and any(r.kind == "lot" for r in rows):
        content = offer_lines(rows)
    elif q.kind == "compare" and len(rows) > 1 and all(r.kind in {"listing", "lot"} for r in rows):
        content = _comparison(rows, cites)
    elif _compact_retail(report, q):
        content = _retail_lines(rows, q)
    else:
        content = ["\n".join(_row_lines(row, cites)) for row in rows]
    if _compact_retail(report, q):
        total = sum(count for _, count in report.excluded)
        reasons = "".join(f" · {count:,} {_text(reason)}" for reason, count in report.excluded)
        unit = "source row" if total == 1 else "source rows"
        content.append(f"Excluded {total:,} {unit}{reasons}")
    elif report.excluded:
        content.append(
            "Excluded · "
            + " · ".join(f"{count:,} {_text(reason)}" for reason, count in report.excluded)
        )
    content.extend(coverage)
    content.extend(cites.lines())
    lines = [_header(report, q, shown)]
    if report.rows and q.kind == "listings" and not _compact_retail(report, q):
        lines.append(f"{sum(c.status == 'refused' for c in report.coverage)} sources refused.")
    if not report.rows and not _compact_retail(report, q):
        attempts = tuple(c for c in report.coverage if c.status != "skipped")
        refused = sum(c.status == "refused" for c in attempts)
        lines.append(
            f"{len(attempts)} source reads · {refused} refused · No usable rows from these reads."
        )
    if clipped:
        lines.append("Reply shortened. Narrow the filters or supply fewer URLs.")
    if content:
        body = "\n".join(content)
        # The boundary is deterministic for offline evaluation and cannot be closed by a field.
        token = blake2s(body.encode(), digest_size=16).hexdigest()
        opening, closing = _delimiters("car source observations", token)
        lines.extend((opening, body, closing))
    return "\n".join(lines)


def render(report: Report, q: CarQuery, *, max_chars: int = 6000) -> str:
    """Fit complete rows with their citations and price terms into the text budget."""
    if isinstance(report, HistoryReport):
        return render_history(report, q, max_chars=max_chars)
    if q.kind == "compare" or (
        q.effective_topic == "fair" and report.rows and report.rows[0].kind == "listing"
    ):
        return render_market(report, q, max_chars=max_chars)
    wanted = min(report.shown, q.limit, len(report.rows))
    read_counts = Counter(item.source for item in report.coverage)
    coverage = list(
        dict.fromkeys(
            _coverage_line(item, include_url=read_counts[item.source] > 1)
            for item in report.coverage
        )
    )
    if _compact_retail(report, q):
        coverage = source_lines(report)
    elif not coverage:
        coverage = ["Source total unknown"]
    for shown in range(wanted, -1, -1):
        reply = _reply(report, q, shown, coverage, clipped=shown < wanted)
        if len(reply) <= max_chars:
            return reply
    for end in range(len(coverage) - 1, -1, -1):
        reply = _reply(report, q, 0, coverage[:end], clipped=True)
        if len(reply) <= max_chars:
            return reply
    # For pathological budgets, return a complete header or nothing, never a partial claim.
    header = _header(report, q, 0)
    return header if len(header) <= max_chars else ""
