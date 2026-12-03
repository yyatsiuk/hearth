"""Keep complete offers with explicit uncertainty for unchecked shopper filters."""

import re
from collections import Counter
from datetime import datetime
from typing import Literal

from hearth.offers.cars.analysis.evidence import claims, labels, number, refs
from hearth.offers.cars.analysis.listing_view import (
    _check_listing,
    _listing_geography,
    listing_distances,
    retail_cars,
)
from hearth.offers.cars.analysis.selection import in_bounds
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Coverage, Ref, Report, Row
from hearth.offers.cars.dealers.addresses import Source
from hearth.offers.cars.dealers.addresses import address as retail_address
from hearth.offers.cars.marketplaces.addresses import address, search_url
from hearth.offers.cars.marketplaces.coverage import InventoryCoverage
from hearth.offers.cars.marketplaces.location_counts import (
    LocationBucket,
    LocationCounts,
    LocationReport,
    bucket,
)
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.model_variants import base_query, model_fits
from hearth.offers.cars.retailers.delivery import delivery_offer

_PLATFORM = "origin_platform"
_INVENTORY_TITLE = re.compile(r"^(Used|New) .+ for Sale\b", re.I)
type _Condition = Literal["used", "new"]
_USED_RETAIL: dict[str, Source] = {"lithia": "lithia", "carmax": "carmax", "carvana": "carvana"}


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


def _vehicle_mismatch(q: CarQuery, row: Row) -> str | None:
    if q.make and {_match_name(value) for value in labels(row, "make")} != {_match_name(q.make)}:
        return "make mismatch"
    # A base-model row ("CR-V", trim "Hybrid EX") fits an asked variant ("CR-V Hybrid").
    if q.model and not model_fits(
        q.model, labels(row, "model"), labels(row, "trim"), labels(row, "fuel"), key=_match_name
    ):
        return "model mismatch"
    return None


def for_vehicle(q: CarQuery, row: Row) -> bool:
    """The row names the asked make and model, or the base model showing the variant."""
    return _vehicle_mismatch(q, row) is None


def _candidate(q: CarQuery, row: Row) -> str | None:  # noqa: PLR0911
    if row.kind != "listing" or not row.refs or not all(_identity(row)):
        return "missing vehicle identity"
    if reason := _vehicle_mismatch(q, row):
        return reason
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


def _search_scope(q: CarQuery, read: Coverage | None, ref: Ref) -> _Condition | None:
    if not read or read.status not in {"ok", "partial"}:
        return None
    # A provider may retain the landing address in the row's provenance after a redirect.
    if (source := _USED_RETAIL.get(read.source)) and all(
        (route := retail_address(source, url)) and route.role == "inventory"
        for url in {read.url, ref.url}
    ):
        return "used"
    # The verified AutoTempest make/model form is the publisher's used-car search.
    if read.source != "autotempest" or q.urls:
        return None
    base = base_query(q)
    forms = {
        search_url("autotempest", q),
        search_url("autotempest", q, alternate=True),
        search_url("autotempest", base) if base else None,
    }
    return "used" if read.url in forms - {None} else None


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


def _receipt(ref: Ref, batch: Batch) -> Coverage | None:
    reads = [c for c in batch.coverage if c.source == ref.source and c.read_at == ref.read_at]
    exact = next((c for c in reads if c.url == ref.url), None)
    return exact or (reads[0] if len(reads) == 1 else None)


def _check_offer(q: CarQuery, delivered: CarQuery, row: Row, excluded: Counter[str]) -> Row | None:
    if "delivered" not in labels(row, "fulfillment"):
        return _check_listing(q, row, excluded)
    checked = _check_listing(delivered, row, excluded)
    # A joined car can also have local stock distances verified on other offers.
    distances = claims(row, "checked_distance_mi")
    if checked and distances:
        return checked.model_copy(update={"claims": (*checked.claims, *distances)})
    return checked


def _eligible_offer(
    q: CarQuery, delivered: CarQuery, row: Row, read: Coverage | None, rejected: Counter[str]
) -> Row | None:
    if reason := _candidate(q, row):
        rejected[reason] += 1
        return None
    scoped = _scoped_row(row, _search_scope(q, read, row.refs[0]))
    offer = _check_offer(q, delivered, delivery_offer(q, scoped, platform(row)), rejected)
    if not q.zip or offer is None:
        return offer
    if "delivered" not in labels(offer, "fulfillment"):
        bound = f"{q.radius_mi} mi from {q.zip}" if q.radius_mi else f"ZIP {q.zip}"
        scope = (
            "stock unchecked"
            if bound.casefold() in labels(offer, "unchecked_bound")
            else "in bounds"
        )
        if (
            scope == "in bounds"
            and q.radius_mi is None
            and not (labels(offer, "location_zip") or labels(offer, "vehicle_zip"))
        ):
            scope = "search from ZIP"
    elif (
        q.radius_mi is not None or labels(offer, "location_zip") or labels(offer, "vehicle_zip")
    ) and _listing_geography(q, offer, listing_distances(q, offer)):
        scope = "in bounds"
    elif labels(offer, "shipping_destination") == {q.zip}:
        scope = "delivery to ZIP"
    else:
        scope = "delivery ZIP unconfirmed"
    observation = Claim(field="location_scope", value=scope, unit=None, refs=offer.refs)
    return offer.model_copy(update={"claims": (*offer.claims, observation)})


def _offer_rank(row: Row) -> tuple[int, bool, int, datetime, str, str]:
    # Prefer a checked card, then the originating publisher; never fill one card's
    # unchecked bounds with measurements copied from another publisher.
    ref = row.refs[0]
    return (
        -len(claims(row, "unchecked_bound")),
        ref.source == platform(row),
        len({c.field for c in row.claims}),
        ref.read_at,
        ref.url,
        row.key,
    )


def listings(
    q: CarQuery, batches: tuple[Batch, ...], *, training: tuple[Row, ...] | None = None
) -> Report:
    excluded: Counter[str] = Counter()
    found: dict[tuple[str, str], Row] = {}
    seen: Counter[Coverage] = Counter()
    scope_counts: dict[Coverage, Counter[LocationBucket]] = {}
    rejected: dict[Coverage, Counter[str]] = {}
    delivered = q.model_copy(update={"zip": None, "radius_mi": None})
    for batch in batches:
        for row in batch.rows:
            read = _receipt(row.refs[0], batch) if row.refs else None
            if read:
                seen[read] += 1
            rejected_row: Counter[str] = Counter()
            offer = _eligible_offer(q, delivered, row, read, rejected_row)
            if not offer:
                excluded.update(rejected_row)
                if read:
                    rejected.setdefault(read, Counter()).update(rejected_row)
                continue
            if read:
                scope_counts.setdefault(read, Counter())[bucket(offer)] += 1
            link = _offer_id(offer)
            assert link is not None
            key = (platform(offer), link)
            if prior := found.get(key):
                excluded["duplicate offer"] += 1
                if _offer_rank(prior) >= _offer_rank(offer):
                    continue
            found[key] = offer
    rows = retail_cars(
        q,
        tuple(found.values()),
        lambda car: _check_offer(q, delivered, car, excluded),
        training=training,
    )
    reads = dict.fromkeys(c for batch in batches for c in batch.coverage)
    return LocationReport(
        rows=rows,
        coverage=tuple(_retail_receipt(c, seen, rejected, scope_counts) for c in reads),
        eligible=len(rows),
        shown=min(q.limit, len(rows)),
        excluded=tuple(excluded.items()),
        sources=refs(rows),
        location_counts=LocationCounts.from_rows(rows) if q.zip else None,
    )


def _retail_receipt(
    read: Coverage,
    seen: Counter[Coverage],
    rejected: dict[Coverage, Counter[str]],
    scope_counts: dict[Coverage, Counter[LocationBucket]],
) -> Coverage:
    if read.status not in {"ok", "partial", "empty"}:
        return read
    counts = LocationCounts.model_validate(scope_counts.get(read, {}))
    notes = f"{seen[read]} cards read · {counts.description()}"
    if skips := rejected.get(read):
        notes += " · " + ", ".join(f"{count} {why}" for why, count in skips.most_common(2))
    if not seen[read]:
        notes += " · no usable rows for this model"
    return InventoryCoverage(
        **read.model_dump(exclude={"reason"}),
        reason=f"{read.reason} {notes}".strip(),
        cards_read=seen[read],
        **counts.model_dump(),
    )
