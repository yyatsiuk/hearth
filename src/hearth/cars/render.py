"""Render a bounded, attributed view of a normalized car report."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from hashlib import blake2s
from zoneinfo import ZoneInfo

from hearth.cars.analysis.presentation import render_market
from hearth.cars.analysis.selection import listing_anchor
from hearth.cars.contracts import CarQuery, Claim, Coverage, Ref, Report, Row, _public_url
from hearth.cars.history.display import HistoryReport, render_history
from hearth.cars.render_offers import offer_lines
from hearth.cars.render_text import _source, _text, _value
from hearth.cars.vin import normalize_vin
from hearth.document_output import _delimiters

_PACIFIC = ZoneInfo("America/Los_Angeles")
_LABELS = {
    "ask_usd": "Advertised ask",
    "selling_usd": "Selling price",
    "sold_price_usd": "Sold price",
    "current_bid_usd": "Current bid",
    "high_bid_usd": "High bid",
    "final_bid_usd": "Final bid",
    "retail_estimate_usd": "Retail estimate",
    "miles": "Mileage",
    "title_label": "Title",
    "accident_label": "Accidents",
    "service_records_label": "Service records",
    "deal_label": "Deal rating",
    "fee_basis": "Fees",
    "tax_basis": "Taxes",
    "doc_fee_usd": "Doc fee",
    "event_date": "Event date",
    "epa_id": "EPA ID",
    "odi_id": "ODI ID",
    "vin_repair_status": "VIN repair status",
    "vin": "VIN",
    "chassis_id": "Observed chassis ID",
}
_PRICE_FIELDS = (
    "ask_usd",
    "selling_usd",
    "out_the_door_usd",
    "sold_price_usd",
    "current_bid_usd",
    "high_bid_usd",
    "final_bid_usd",
    "buy_it_now_usd",
)
_PRICE_TERMS = ("deal_label", "fee_basis", "tax_basis")
_ID_FIELDS = ("year", "make", "model", "trim", "vin", "location")
_HISTORY = (
    "title_label",
    "damage",
    "primary_damage",
    "owners",
    "accident_label",
    "service_records_label",
)
_PREFERENCE = (*_PRICE_FIELDS, "miles", "odometer_qualifier", *_HISTORY)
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


def _label(field: str) -> str:
    return _text(_LABELS.get(field, field.removesuffix("_usd").replace("_", " ").capitalize()))


@dataclass
class _Citations:
    # Several field locators may come from one dated read. Use one footer line for that read.
    entries: dict[tuple[str, str, datetime], tuple[int, list[str]]] = field(default_factory=dict)

    def cite(self, refs: tuple[Ref, ...]) -> str:
        indexes: dict[int, None] = {}
        for ref in refs:
            index, locators = self.entries.setdefault(
                (ref.source, ref.url, ref.read_at), (len(self.entries) + 1, [])
            )
            locator = _text(ref.locator)
            if ref.published_on:
                locator += f" (published {ref.published_on})"
            if locator not in locators:
                locators.append(locator)
            indexes[index] = None
        return " [" + ",".join(map(str, indexes)) + "]" if indexes else ""

    def lines(self) -> list[str]:
        return [
            f"[{index}] {_source(source)} · {read_at.astimezone(_PACIFIC).date()} · "
            f"<{url}> · {' / '.join(locators)}"
            for (source, url, read_at), (index, locators) in self.entries.items()
        ]


def _observations(row: Row) -> dict[str, tuple[Claim, ...]]:
    # Identical claims share a citation; different values or qualifications stay visible.
    groups: dict[str, dict[tuple[object, ...], Claim]] = {}
    for claim in row.claims:
        values = groups.setdefault(claim.field, {})
        price_refs = claim.refs if claim.field in (*_PRICE_FIELDS, *_PRICE_TERMS) else ()
        key = (type(claim.value), claim.value, claim.unit, claim.qualifier, price_refs)
        if prior := values.get(key):
            refs = tuple(dict.fromkeys((*prior.refs, *claim.refs)))
            values[key] = claim.model_copy(update={"refs": refs})
        else:
            values[key] = claim
    return {name: tuple(values.values()) for name, values in groups.items()}


def _identity(row: Row, claims: dict[str, tuple[Claim, ...]], cites: _Citations) -> str:
    title: list[str] = []
    extras: list[str] = []
    refs = list(row.refs)
    for name in _ID_FIELDS:
        values = claims.get(name, ())
        if len(values) != 1 or values[0].qualifier:
            continue  # Keep contested or qualified identity claims in their own lines.
        claim = claims.pop(name)[0]
        refs.extend(claim.refs)
        if name == "vin":
            label = "VIN" if normalize_vin(str(claim.value)) else "Observed chassis ID"
            extras.append(f"{label} {_value(claim)}")
        else:
            (extras if name == "location" else title).append(_value(claim))
    heading = " ".join(title) or row.kind.capitalize()
    return " · ".join((heading, *extras)) + cites.cite(tuple(refs))


def _item(claim: Claim, cites: _Citations) -> str:
    qualifier = f" ({_text(claim.qualifier)})" if claim.qualifier else ""
    return _value(claim) + qualifier + cites.cite(claim.refs)


def _term_links(
    term: Claim,
    prices: tuple[Claim, ...],
) -> tuple[Claim, ...]:
    related = tuple(price for price in prices if set(term.refs).intersection(price.refs))
    if term.field == "deal_label":
        return tuple(price for price in related if price.field == "ask_usd")
    # A term with its own locator can be linked explicitly by price-field qualifier
    # if it comes from the same dated read.
    if term.qualifier in _PRICE_FIELDS:
        reads = {(ref.source, ref.url, ref.read_at) for ref in term.refs}
        return tuple(
            price
            for price in prices
            if price.field == term.qualifier
            and any((ref.source, ref.url, ref.read_at) in reads for ref in price.refs)
        )
    return related


def _price_lines(remaining: dict[str, tuple[Claim, ...]], cites: _Citations) -> list[str]:
    prices = tuple(claim for name in _PRICE_FIELDS for claim in remaining.pop(name, ()))
    terms: dict[Claim, list[Claim]] = {price: [] for price in prices}
    for name in _PRICE_TERMS:
        unmatched: list[Claim] = []
        for term in remaining.pop(name, ()):
            linked = _term_links(term, prices)
            if len(linked) == 1:
                terms[linked[0]].append(term)
            else:
                unmatched.append(term)
        if unmatched:
            remaining[name] = tuple(unmatched)
    return [_price_line(price, terms[price], cites) for price in prices]


def _price_line(price: Claim, terms: list[Claim], cites: _Citations) -> str:
    source = " / ".join(dict.fromkeys(_source(ref.source) for ref in price.refs))
    pieces = [f"{source} {_label(price.field)} {_item(price, cites)}"]
    for name, default in (
        ("deal_label", ""),
        ("fee_basis", "fees not stated"),
        ("tax_basis", "taxes not stated"),
    ):
        matching = [_item(term, cites) for term in terms if term.field == name]
        if matching or default:
            pieces.append(" / ".join(matching) if matching else default)
    return " · ".join(pieces)


def _claim_line(name: str, values: tuple[Claim, ...], cites: _Citations) -> str:
    text = " / ".join(_item(claim, cites) for claim in values)
    different = len({claim.value for claim in values}) > 1
    conflict = " (conflicting reports)" if different and name in {"miles", "vin"} else ""
    return f"{_label(name)}{conflict} · {text}"


def _row_lines(row: Row, cites: _Citations) -> list[str]:
    remaining = _observations(row)
    heading = _identity(row, remaining, cites)
    prices = _price_lines(remaining, cites)
    fields: tuple[str, ...] = (
        ("miles", "title_label", "owners", "accident_label")
        if row.kind
        in {
            "listing",
            "lot",
        }
        else ()
    )
    if fields and not any(claim.field == "vin" for claim in row.claims):
        fields += ("vin",)
    details: list[str] = []
    for name in dict.fromkeys((*_PREFERENCE, *fields, *remaining)):
        values = remaining.get(name, ())
        if values:
            details.append(_claim_line(name, values, cites))
        elif name in fields:
            details.append(f"{_label(name)} · not stated")
    if row.kind == "listing" and not prices:
        prices = ["Advertised ask · not stated"]
    return [heading, *prices, *details]


def _comparison(rows: tuple[Row, ...], cites: _Citations) -> list[str]:
    lines = [
        "| Vehicle | Price and terms | Mileage | Title, damage and reported history |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        remaining = _observations(row)
        heading = _identity(row, remaining, cites)
        prices = _price_lines(remaining, cites) or ["not stated"]
        miles = remaining.pop("miles", ())
        mileage = _claim_line("miles", miles, cites) if miles else "not stated"
        if odometer := remaining.pop("odometer_qualifier", ()):
            mileage += " · " + _claim_line("odometer_qualifier", odometer, cites)
        details = []
        for name in dict.fromkeys((*_HISTORY, *remaining)):
            if values := remaining.get(name, ()):
                details.append(_claim_line(name, values, cites))
            elif name in {"title_label", "damage", "owners", "accident_label"}:
                details.append(f"{_label(name)} not stated")
        lines.append(f"| {heading} | {' · '.join(prices)} | {mileage} | {' · '.join(details)} |")
    return lines


def _coverage_line(coverage: Coverage, *, include_url: bool) -> str:
    prefix = _source(coverage.source)
    if coverage.source_total is None:
        total = "source total unknown"
    else:
        total = f"source lists {coverage.source_total:,} before verification"
    if coverage.status == "ok" and not coverage.reason:
        address = f" · <{coverage.url}>" if include_url else ""
        return f"{prefix} · {total}{address}"
    date = f" · {coverage.read_at.astimezone(_PACIFIC).date()}" if coverage.read_at else ""
    note = f" · {_text(coverage.reason)}" if coverage.reason else ""
    action = coverage.human_action
    if not action and coverage.status == "refused":
        action = "Open this public page in your browser."
    handoff = f" · {_text(action)}" if action else ""
    return f"{prefix} · {coverage.status}{date} · {total}{note}{handoff} · <{coverage.url}>"


def _compact_retail(report: Report, q: CarQuery) -> bool:
    return (
        q.kind == "listings"
        and q.effective_market in {"new", "used"}
        and q.effective_state == "active"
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
    sources: dict[tuple[str, ...], list[str]] = {}
    for source, fields in missing.items():
        labels = tuple(label for key, label in _CARD_FIELDS if key in fields)
        if labels:
            sources.setdefault(labels, []).append(source)
    summary = " · ".join(
        f"{', '.join(keys)} not stated by {', '.join(names)}" for keys, names in sources.items()
    )
    return f"{summary} (on some shown cards)" if summary else ""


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
            source, via = _card_source(anchor, fields, row)
            absent = missing.setdefault(source + via, set())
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
    legend = [_missing_fields(missing)]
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
        return (
            f"Showing {shown:,} of {report.eligible:,} verified {unit}"
            f" · {report.eligible - unchecked:,} in bounds · {unchecked:,} unchecked{price_count}"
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
    if report.rows and q.kind == "listings":
        lines.append(f"{sum(c.status == 'refused' for c in report.coverage)} sources refused.")
    if not report.rows:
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
    if not coverage:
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
