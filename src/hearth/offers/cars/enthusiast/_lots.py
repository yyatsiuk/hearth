"""Public salvage lots and scoped historical appearances."""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.enthusiast._evidence import Evidence, heading_matches_path, make_row, usd
from hearth.offers.cars.enthusiast._markdown import (
    Label,
    Section,
    cards,
    clean,
    split_product,
    subjects,
)
from hearth.offers.cars.enthusiast._provider import AuctionSource, model_slug

from ._layouts import archive_table, bidcars_record, iaa_inventory, lot_id

_COPART_LOT = r"/lot/(\d{6,12})(?:/[a-zA-Z0-9-]+)?/?"
_IAA_DETAIL = r"/VehicleDetail/(\d{6,12})(?:~US)?/?"
_BIDCARS_LOT = r"/en/lot/([12]-(\d{6,12}))/[A-Za-z0-9-]+-[A-HJ-NPR-Z0-9]{17}/?"
_ARCHIVE_LOT = r"/automobile/[a-z0-9-]+/[a-z0-9-]+/([a-z0-9]{6,24})-[a-z0-9_-]+/?"
_ARCHIVES = frozenset(("bidcars", "autoauctionhistory"))
_PRODUCT_HEAD = re.compile(r"^(?:\*\*Product\*\*\s*|#+\s*Product:\s*)(.+)$", re.I)
_PRODUCT_SOURCE = re.compile(r"^\*Product facts from [^*]*\bJSON-LD\b[^*]*\*\s*$", re.I)
_CLOSED = frozenset(("sold", "closed", "ended", "not sold", "auction ended", "sale ended"))
_PACIFIC = ZoneInfo("America/Los_Angeles")
_REGIONAL_CLOCKS = {
    "PT": _PACIFIC,
    "MT": ZoneInfo("America/Denver"),
    "CT": ZoneInfo("America/Chicago"),
    "ET": ZoneInfo("America/New_York"),
}
_ZONE_OFFSETS = {
    "PST": -8,
    "PDT": -7,
    "MST": -7,
    "MDT": -6,
    "CST": -6,
    "CDT": -5,
    "EST": -5,
    "EDT": -4,
    "UTC": 0,
    "GMT": 0,
}
_ID_LABELS = ("Lot Number", "Lot #", "Lot", "Stock Number", "Stock #")


def _printed_id(section: Section) -> Label | None:
    label = section.one(*_ID_LABELS)
    if label and (parsed := lot_id(label.value)):
        return Label(label.name, parsed[1], label.line)
    return None


def _lot_number(e: Evidence, url_id: str | None) -> tuple[Claim, ...] | None:
    field = "stock_id" if e.ref.source == "iaa" else "lot_id"
    observed = _printed_id(e.section)
    shown = observed.value if observed else None
    if len({item.value for item in e.section.labels(*_ID_LABELS) if item.value}) > 1:
        return None
    if shown and url_id and shown != url_id:
        return None
    value = shown or url_id
    if value is None:
        return None
    label = observed if observed and shown else Label("public lot ID", "", e.section.start)
    return (e.claim(field, value, label),)


def _product(e: Evidence, product: str) -> tuple[Claim, ...]:
    if not product:
        return ()
    lines = tuple(product.splitlines())
    found = _PRODUCT_HEAD.fullmatch(lines[0])
    if found is None or _PRODUCT_SOURCE.fullmatch(lines[-1]) is None:
        return ()
    # The structured product must name the same title; its generic amount has no lot price basis.
    if clean(found[1]).casefold() != e.section.title.casefold():
        return ()
    part = Section("", 1, lines[1:-1])
    for label in part.labels("Declared price", "Price"):
        if label.name.casefold() == "price" and "visible price" in lines[-1].casefold():
            continue
        if part.one(label.name) is None or (amount := usd(label.value)) is None:
            continue
        product_label = Label("JSON-LD Product price", "", label.line + 1)
        return (
            e.claim(
                "unclassified_product_price_usd",
                amount,
                product_label,
                unit="USD",
                qualifier="JSON-LD Product price with unclassified auction basis",
            ),
        )
    return ()


def _archive_claims(e: Evidence, id_in_route: str | None) -> tuple[Claim, ...]:
    channel = e.first("Auction", "Auction House", "Auction Source", "Source")
    name = channel.value.casefold() if channel else ""
    if (
        channel is None
        and (label := e.section.one(*_ID_LABELS))
        and (embedded := lot_id(label.value))
    ):
        name = (embedded[0] or "").casefold()
        if name:
            channel = Label("venue in lot number", name, label.line)
    venue = {"copart": "Copart", "iaa": "IAA", "iaai": "IAA", "insurance auto auctions": "IAA"}.get(
        name
    )
    if not venue:
        return ()
    # The ledger confirms the 1- namespace for Copart only.
    if id_in_route is not None and id_in_route.startswith("1-") and venue != "Copart":
        return ()
    base = channel or Label("archive venue identifier", "", e.section.start)
    dates = e.dates("Auction Ended", "Ended", "Auction Date", "Sale Date", "Sold Date")
    if not dates:
        return ()
    bid = e.first("Final Bid")
    price: tuple[Claim, ...]
    if bid and bid.value.casefold() == "hidden":
        price = (e.claim("final_bid_visibility", "Hidden", bid),)
    else:
        price = e.price("final_bid_usd", "Final Bid")
    return (e.claim("venue", venue, base), *dates, e.claim("auction_state", "ended", base), *price)


def _elapsed(dates: tuple[Claim, ...], read_at: datetime) -> bool:
    if not dates:
        return False
    day = date.fromisoformat(str(dates[0].value))
    if len(dates) == 2:
        clock, _, token = str(dates[1].value).upper().rpartition(" ")
        offset = _ZONE_OFFSETS.get(token)
        zone = _REGIONAL_CLOCKS.get(token) if offset is None else timezone(timedelta(hours=offset))
        if zone is not None:
            for fmt in ("%I:%M %p", "%I:%M%p", "%I %p", "%H:%M"):
                try:
                    local = datetime.combine(day, datetime.strptime(clock, fmt).time(), zone)
                except ValueError:
                    continue
                # A regional clock can repeat in fall. Wait until both possible times passed.
                return max(local.astimezone(UTC), local.replace(fold=1).astimezone(UTC)) <= read_at
    # A date or a time without a stated zone only supports day-level expiration.
    return day < read_at.astimezone(_PACIFIC).date()


def _live_claims(e: Evidence, venue: str, *, inventory: bool) -> tuple[Claim, ...]:
    label = Label("public auction lot", "", e.section.start)
    bid = e.price("current_bid_usd", "Current Bid", "Pre-Bid", "Pre Bid")
    dates = e.dates("Sale Date", "Auction Date", "Sale Time", "Auction Time", "Sale Date/Time")
    state = e.first("Auction Status", "Sale Status", "Status")
    explicit = state.value.casefold() if state else ""
    standalone_close = next(
        (
            Label("auction outcome", line, number)
            for number, line in e.section.visible()
            if line.casefold().rstrip(".") in _CLOSED
            or re.match(r"^(?:Sold for|Bid to)\s+\$", line, re.I)
        ),
        None,
    )
    if explicit in _CLOSED or standalone_close:
        closing = standalone_close or state or label
        return (
            e.claim("venue", venue, label),
            *dates,
            e.claim("auction_state", "ended", closing),
            *e.price("final_bid_usd", "Final Bid"),
        )
    if _elapsed(dates, e.ref.read_at):
        # A past scheduled date rules out an active offer but proves no auction outcome.
        return (e.claim("venue", venue, label), *dates)
    active = (e.claim("auction_state", "active", label),) if bid or inventory or dates else ()
    return (
        e.claim("venue", venue, label),
        *active,
        *bid,
        *dates,
        *e.price("buy_it_now_usd", "Buy It Now", "Buy Now"),
    )


def _row(
    e: Evidence,
    item: str,
    *,
    url_id: str | None,
    archive_route: str | None = None,
    product: str = "",
    inventory: bool = False,
) -> Row | None:
    lot = _lot_number(e, url_id)
    if not e.identity() or lot is None:
        return None
    archived = e.ref.source in _ARCHIVES
    if archived:
        event_claims = _archive_claims(e, archive_route)
        if not event_claims or not any(claim.field == "vin" for claim in e.vin()):
            return None
        event = next(claim.value for claim in event_claims if claim.field == "event_date")
        item = f"{item}@{event}"
    else:
        venue = "Copart" if e.ref.source == "copart" else "IAA"
        event_claims = _live_claims(e, venue, inventory=inventory)
    label = Label("auction lot", "", e.section.start)
    return make_row(
        e,
        f"{e.ref.source}/{item}",
        (
            *e.common(),
            *lot,
            *event_claims,
            *e.price(
                "retail_estimate_usd",
                "Estimated Retail Value",
                "Est. Retail Value",
                "Estimated Retail",
                "Retail Value",
                "Retail Estimate",
                "ACV",
            ),
            *_product(e, product),
            e.claim("seller_type", "unknown", label),
        ),
        archived=archived,
    )


def _active(
    source: AuctionSource, _q: CarQuery, target: ReadTarget, doc: Document
) -> tuple[Row, ...]:
    product, lines, start = split_product(doc.markdown)
    pattern = _COPART_LOT if source.key == "copart" else _IAA_DETAIL

    def key_for(url: str) -> str | None:
        if source.role(url) != "detail":
            return None
        matched = re.fullmatch(pattern, urlsplit(url).path)
        return matched[1] if matched else None

    sections: tuple[Section, ...]
    if item := key_for(doc.final_url):
        path = urlsplit(doc.final_url).path
        displayed = tuple(subjects(lines, start))
        sections = _salvage_subjects(source.key, displayed, item, path)
        if len(sections) != 1:
            return ()
    elif source.role(target.url) == "inventory":
        sections = tuple(cards(lines, start, target.url, key_for, unlinked=True))
    else:
        return ()
    result: list[Row] = []
    for block in sections:
        url_lot = item or (key_for(block.link) if block.link else None)
        section = iaa_inventory(block) if source.key == "iaa" and item is None else block
        if item:
            section = replace(section, link=target.url)
        printed = _printed_id(section)
        shown = printed.value if printed else None
        # IAA's public portal ID and displayed stock number are separate namespaces.
        lot = shown if source.key == "iaa" else url_lot or shown
        if lot is None:
            continue
        ref = Ref(
            source=source.key,
            url=target.url,
            read_at=doc.fetched_at,
            locator=f"{'Stock' if source.key == 'iaa' else 'Lot'} {lot}",
        )
        row = _row(
            Evidence(ref, section),
            lot,
            url_id=lot,
            product=product if item else "",
            inventory=item is None,
        )
        if row:
            result.append(row)
    return tuple(result)


def _salvage_subjects(
    source: str,
    displayed: tuple[Section, ...],
    item: str,
    path: str,
) -> tuple[Section, ...]:
    if source == "iaa":
        return tuple(s for s in displayed if _printed_id(s) is not None)
    matched = tuple(s for s in displayed if (shown := _printed_id(s)) and shown.value == item)
    return matched or tuple(s for s in displayed if heading_matches_path(s.title, path))


def _archive(
    source: AuctionSource, _q: CarQuery, target: ReadTarget, doc: Document
) -> tuple[Row, ...]:
    if source.role(target.url) != "record":
        return ()
    _, lines, start = split_product(doc.markdown)
    bidcars = source.key == "bidcars"
    pattern = _BIDCARS_LOT if bidcars else _ARCHIVE_LOT
    match = re.fullmatch(pattern, urlsplit(doc.final_url).path)
    if match is None:
        return ()
    route = urlsplit(doc.final_url).path
    archived = archive_table(lines, start) if not bidcars else None
    candidates = (archived,) if archived else tuple(subjects(lines, start))
    sections = [s for s in candidates if heading_matches_path(s.title, route, year=bidcars)]
    if len(sections) != 1:
        return ()
    section = sections[0]
    if bidcars:
        section = bidcars_record(section, lines[: section.start - start], start)
    locator = f"Archived lot {match[2]}" if bidcars else "Basic Information · archived lot"
    ref = Ref(source=source.key, url=target.url, read_at=doc.fetched_at, locator=locator)
    row = _row(
        Evidence(ref, section),
        match[1],
        url_id=match[2] if bidcars else None,
        archive_route=match[1] if bidcars else None,
    )
    if row and bidcars:
        route_vin = urlsplit(doc.final_url).path.rstrip("/").rsplit("-", 1)[-1]
        if not any(c.field == "vin" and c.value == route_vin.upper() for c in row.claims):
            return ()
    return (row,) if row else ()


def _inventory_terms(q: CarQuery) -> tuple[str, str] | None:
    if (
        q.kind != "listings"
        or q.effective_market != "salvage"
        or q.effective_state != "active"
        or q.vin
    ):
        return None
    make, model = model_slug(q.make), model_slug(q.model)
    return (make, model) if make and model else None


def _active_route(q: CarQuery, *, iaa: bool) -> str | None:
    if not (terms := _inventory_terms(q)):
        return None
    make, model = terms
    if iaa:
        return f"https://www.iaai.com/VehicleListing/{make}/{model}"
    return f"https://www.copart.com/vehicle-search-model/{make.lower()}/{model.lower()}"


def _copart_notes(_q: CarQuery, doc: Document) -> tuple[str, int | None]:
    count = re.search(r"^Showing [\d,]+ to [\d,]+ of (\d[\d,]{0,12}) entries$", doc.markdown, re.M)
    if count and (total := int(count[1].replace(",", ""))):
        return "", total
    if count and count[0] == "Showing 0 to 0 of 0 entries":
        return "Public results table says “Showing 0 to 0 of 0 entries.”", None
    return "", None


def _iaa_notes(_q: CarQuery, doc: Document) -> tuple[str, int | None]:
    if not doc.markdown.strip() and doc.http_status == 200:
        return "Public page returned HTTP 200. No readable text, lot rows, count or filters.", None
    return "", None


COPART = AuctionSource(
    "copart",
    "www.copart.com",
    ((r"/vehicle-search-model/[a-z0-9-]+/[a-z0-9-]+/?", "inventory"), (_COPART_LOT, "detail")),
    _active,
    lambda q: _active_route(q, iaa=False),
    _copart_notes,
)
IAA = AuctionSource(
    "iaa",
    "www.iaai.com",
    ((r"/VehicleListing/[a-zA-Z0-9-]+/[a-zA-Z0-9-]+/?", "inventory"), (_IAA_DETAIL, "detail")),
    _active,
    lambda q: _active_route(q, iaa=True),
    _iaa_notes,
)
_BIDCARS_SEARCH = (
    r"/en/search/results\?search-type=filters(?:&status=All)?"
    r"&make=[A-Za-z0-9-]+&model=[A-Za-z0-9-]+"
    r"(?:&year-from=\d{4}&year-to=\d{4}&auction-type=All)?"
)


def _bidcars_route(q: CarQuery) -> str | None:
    if terms := _inventory_terms(q):
        make, model = terms
        return f"https://bid.cars/en/search/results?search-type=filters&make={make}&model={model}"
    return None


def _bidcars_notes(_q: CarQuery, doc: Document) -> tuple[str, int | None]:
    if "Archived Auctions" in doc.markdown:
        note = "Public page exposes the search filters and an Archived Auctions link."
        if re.search(r"^\s*-?\s*\[All \(0\)\]", doc.markdown, re.M):
            note += " The page shows All (0)."
        return note + " No usable live lot cards on this read.", None
    return "", None


BIDCARS = AuctionSource(
    "bidcars",
    "bid.cars",
    ((_BIDCARS_LOT, "record"), (_BIDCARS_SEARCH, "inventory")),
    _archive,
    _bidcars_route,
    _bidcars_notes,
)
AUTOAUCTIONHISTORY = AuctionSource(
    "autoauctionhistory",
    "autoauctionhistory.com",
    ((_ARCHIVE_LOT, "record"), (r"/", "inventory")),
    _archive,
)
