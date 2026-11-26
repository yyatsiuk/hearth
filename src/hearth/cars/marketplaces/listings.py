"""Keep complete offers with explicit uncertainty for unchecked shopper filters."""

import re
from collections import Counter
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from hearth.cars.analysis.evidence import claims, labels, number, refs
from hearth.cars.analysis.selection import (
    _check_listing,
    _retail_groups,
    _retail_sort_key,
    in_bounds,
)
from hearth.cars.contracts import Batch, CarQuery, Claim, Coverage, Report, Row
from hearth.cars.marketplaces.addresses import address, search_url
from hearth.cars.marketplaces.structured import InventoryDocument
from hearth.cars.retailers.delivery import delivery_offer

_PLATFORM = "origin_platform"
_INVENTORY_TITLE = re.compile(r"^(Used|New) .+ for Sale\b", re.I)
type _Condition = Literal["used", "new"]
type _Read = tuple[str, str, datetime | None]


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
    scope = _structured_search_scope(doc)
    structured: list[Row] = []
    for original in doc.inventory:
        if original.key in batch.unavailable_keys:
            continue
        row = original
        previous = visible.pop(_offer_id(row) or "", None)
        if previous and _identity(previous) == _identity(row) and _same_vin(previous, row):
            # Lithia's explicitly labelled cash price is distinct from its schema's offer total.
            if row.refs[0].source == "lithia" and claims(previous, "ask_usd"):
                row = _fill(previous, row)
            else:
                row = _fill(row, previous)
        if scope is not None and previous is None and row.refs[0].source == "autotrader":
            row = _scoped_row(row, scope)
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


def _candidate(q: CarQuery, row: Row) -> str | None:  # noqa: PLR0911
    if row.kind != "listing" or not row.refs or not all(_identity(row)):
        return "missing vehicle identity"
    for name, expected in (("make", q.make), ("model", q.model)):
        values = {_match_name(value) for value in labels(row, name)}
        if expected and values != {_match_name(expected)}:
            return f"{name} mismatch"
    years = {number(claim, None) for claim in claims(row, "year")}
    if len(years) != 1 or None in years:
        return "ambiguous model year"
    year = next(iter(years))
    assert year is not None
    if q.years is not None and not in_bounds(year, q.years):
        return "model year outside bound"
    prices = {number(claim, "USD") for claim in claims(row, "ask_usd")}
    if not _offer_id(row) or len(prices) != 1 or None in prices:
        return "missing cash ask or listing link"
    price = next(iter(prices))
    assert price is not None
    if price <= 0 or (q.price_usd is not None and not in_bounds(price, q.price_usd)):
        return "asking price outside bound"
    return None


def _search_scope(q: CarQuery, read: Coverage) -> _Condition | None:
    if read.status not in {"ok", "partial"}:
        return None
    parts = urlsplit(read.url)
    if (
        read.source == "lithia"
        and parts.hostname in {"lithia.com", "www.lithia.com"}
        and parts.path == "/used-inventory/index.htm"
    ):
        return "used"
    if read.source in {"carvana", "carmax"} and parts.hostname == f"www.{read.source}.com":
        # Structured cards from these used-car retailers sometimes omit itemCondition.
        return "used"
    # The verified AutoTempest make/model form is the publisher's used-car search.
    if read.source == "autotempest" and not q.urls and read.url == search_url("autotempest", q):
        return "used"
    return None


def _structured_search_scope(doc: InventoryDocument) -> _Condition | None:
    route = address("autotrader", doc.final_url)
    if (
        doc.ok
        and route
        and not route.listing_id
        and (title := _INVENTORY_TITLE.match(doc.title or ""))
    ):
        return "new" if title[1].casefold() == "new" else "used"
    return None


def _scoped_row(row: Row, condition: _Condition | None) -> Row:
    if condition is None:
        return row
    if (labels(row, "condition") | labels(row, "market")) & {
        "used",
        "new",
        "cpo",
        "certified used",
    }:
        return row
    ref = row.refs[0]
    claim = Claim(
        field="condition", value=condition, refs=(ref,), unit=None, qualifier="search scope"
    )
    return row.model_copy(update={"claims": (*row.claims, claim)})


def listings(q: CarQuery, batches: tuple[Batch, ...]) -> Report:
    excluded: Counter[str] = Counter()
    found: dict[tuple[str, str], Row] = {}
    seen: Counter[str] = Counter()
    rejected: dict[str, Counter[str]] = {}
    coverage = tuple(dict.fromkeys(c for batch in batches for c in batch.coverage))
    scopes: dict[_Read, _Condition] = {
        (c.source, c.url, c.read_at): condition
        for c in coverage
        if (condition := _search_scope(q, c)) is not None
    }
    for batch in batches:
        for row in batch.rows:
            if not row.refs:
                excluded["missing vehicle identity"] += 1
                continue
            source = row.refs[0].source
            seen[source] += 1
            if reason := _candidate(q, row):
                excluded[reason] += 1
                rejected.setdefault(source, Counter())[reason] += 1
                continue
            link = _offer_id(row)
            assert link is not None
            key = (platform(row), link)
            if key in found:
                excluded["duplicate offer"] += 1
                continue
            ref = row.refs[0]
            scoped_row = _scoped_row(row, scopes.get((ref.source, ref.url, ref.read_at)))
            found[key] = delivery_offer(q, scoped_row, platform(row))
    checked, rows = _checked_cars(q, tuple(found.values()), excluded)
    report = Report(
        rows=rows,
        coverage=coverage,
        eligible=len(rows),
        shown=min(q.limit, len(rows)),
        excluded=tuple(excluded.items()),
        sources=refs(rows),
    )
    scoped = Counter(
        source
        for row in checked
        if not claims(row, "unchecked_bound")
        for source in {ref.source for ref in row.refs}
    )
    unchecked = Counter(
        source
        for row in checked
        if claims(row, "unchecked_bound")
        for source in {ref.source for ref in row.refs}
    )
    coverage = tuple(_retail_receipt(c, seen, rejected, scoped, unchecked) for c in coverage)
    return report.model_copy(update={"coverage": coverage})


def _checked_cars(
    q: CarQuery, rows: tuple[Row, ...], excluded: Counter[str]
) -> tuple[tuple[Row, ...], tuple[Row, ...]]:
    delivered = q.model_copy(update={"zip": None, "radius_mi": None})

    def check(row: Row) -> Row | None:
        if "delivered" not in labels(row, "fulfillment"):
            return _check_listing(q, row, excluded)
        checked = _check_listing(delivered, row, excluded)
        # A joined car can still have local stock distances verified on other offers.
        distances = claims(row, "checked_distance_mi")
        if checked and distances:
            return checked.model_copy(update={"claims": (*checked.claims, *distances)})
        return checked

    offers = tuple(offer for row in rows if (offer := check(row)) is not None)
    original = set(offers)
    grouped = (
        car
        for group in _retail_groups(offers)
        if (car := group if group in original else check(group)) is not None
    )
    return offers, tuple(sorted(grouped, key=lambda row: _retail_sort_key(q, row)))


def _retail_receipt(
    read: Coverage,
    seen: Counter[str],
    rejected: dict[str, Counter[str]],
    scoped: Counter[str],
    unchecked: Counter[str],
) -> Coverage:
    if read.status not in {"ok", "partial", "empty"}:
        return read
    source = read.source
    notes = f"{scoped[source]} in bounds, {unchecked[source]} unchecked"
    if skips := rejected.get(source):
        notes += " · " + ", ".join(f"{count} {why}" for why, count in skips.most_common(2))
    if not seen[source]:
        notes += " · no usable rows for this model"
    return read.model_copy(update={"reason": f"{read.reason} {notes}".strip()})
