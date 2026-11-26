"""Enthusiast auction results. Each amount must be attached to its publisher's sale label."""

import re
from dataclasses import replace
from datetime import datetime
from urllib.parse import urlsplit

from hearth.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.models import Document

from ._evidence import Evidence, heading_matches_path, location, make_row
from ._markdown import Label, cards, detail_subject, linked_label, split_product
from ._outcomes import _RESERVED, closing_claims, running_claims
from ._provider import AuctionSource

_CAB_DETAIL = r"/auctions/([A-Za-z0-9]{8})/[a-z0-9]+(?:-[a-z0-9]+)*/?"
_BAT_DETAIL = r"/listing/([a-z0-9]+(?:-[a-z0-9]+)*)/?"
_CLASSIC_INDEX = r"/m/[a-z0-9-]+/[a-z0-9-]+/[a-z0-9-]+/?"
_CLASSIC_DETAIL_ID = r"/veh/[A-Za-z0-9-]+-([A-Za-z0-9]{6,12})/?"
_CAB_OUTCOME = re.compile(r"^(Sold for|Bid to)\s+(\$.+)$")
_VENUES = {"Bring a Trailer", "Cars & Bids", "Mecum", "Barrett-Jackson", "RM Sotheby's"}
_ITEMS = frozenset(("other items included", "other items included in sale"))
_INCONSISTENCY = re.compile(
    r"\b(?:odometer|mileage)\s+(?:reading\s+)?(?:inconsistency|discrepancy)\b"
    r"[^.!?\n]{0,72}?\b([A-Z][a-z]{2,8})\s+(20\d{2})\b",
    re.I,
)
_NARRATIVE = frozenset(
    (
        "highlights",
        "equipment",
        "modifications",
        "known flaws",
        "recent service history",
        *_ITEMS,
        "seller notes",
        "ownership history",
        "seller q&a",
    )
)


def _service(e: Evidence) -> tuple[Claim, ...]:
    claims: list[Claim] = []
    in_items = False
    in_notes = False
    for index, raw in enumerate(e.section.lines):
        line = e.section.start + index
        heading = re.match(r"^#{1,6}\s+(.+)$", raw)
        if heading:
            section = heading[1].strip().casefold()
            in_items = section in _ITEMS
            in_notes = section == "seller notes"
        if in_items and re.fullmatch(r"(?:[-*]\s+)?service records[.]?", raw, re.I):
            label = Label("Other Items Included", "", line)
            claims.append(e.claim("service_records_label", "Service records", label))
        if in_notes and (match := _INCONSISTENCY.search(raw)):
            for fmt in ("%B %Y", "%b %Y"):
                try:
                    month = datetime.strptime(f"{match[1]} {match[2]}", fmt).strftime("%Y-%m")
                except ValueError:
                    continue
                label = Label("Seller Notes", "", line)
                claims.append(
                    e.claim(
                        "mileage_inconsistency_month",
                        month,
                        label,
                        qualifier="Publisher reports a mileage inconsistency",
                    )
                )
                break
    return tuple(claims)


def _standalone_geo(e: Evidence) -> tuple[Claim, ...]:
    country: Label | None = None
    for number, line in e.section.visible():
        for part in line.split(" · "):
            if geo := location(part):
                label = Label("displayed vehicle location", "", number)
                return (e.claim("location", geo[0], label), e.claim("country", geo[1], label))
            if part in {"USA", "United States", "Canada"}:
                country = Label("displayed country", part, number)
    if country:
        return (e.claim("country", "CA" if country.value == "Canada" else "US", country),)
    return ()


def _lot(e: Evidence, key: str, venue: str, *, detail: bool) -> Row | None:
    identity = e.identity()
    if not identity:
        return None
    main = Evidence(e.ref, e.section.before(_NARRATIVE))
    outcome = closing_claims(main, e if detail else None) or running_claims(main)
    if not outcome and not (detail and e.ref.source == "cars_bids"):
        return None
    if e.ref.source == "classic" and not any(c.field == "sold_price_usd" for c in outcome):
        return None
    channel = _venue_claims(main, venue)
    terms = _terms(main)
    common = main.common(indicated=e.ref.source == "cars_bids")
    geography = () if any(item.field == "country" for item in common) else _standalone_geo(main)
    history = _service(e) if detail and e.ref.source == "cars_bids" else ()
    return make_row(
        e,
        key,
        (
            *common,
            *geography,
            *channel,
            *outcome,
            *terms,
            *history,
        ),
    )


def _venue_claims(e: Evidence, venue: str) -> tuple[Claim, ...]:
    if e.ref.source != "classic":
        return (e.claim("venue", venue, Label("auction card", "", e.section.start)),)
    # CLASSIC.COM republishes transactions from other venues.
    for number, line in enumerate(e.section.lines, e.section.start):
        linked = linked_label(line, e.ref.url)
        if linked and linked[0] in _VENUES:
            return (e.claim("venue", linked[0], Label("named auction venue", "", number)),)
    return ()


def _terms(e: Evidence) -> tuple[Claim, ...]:
    seller_label = e.first("Seller Type")
    seller = {"private party": "private", "private": "private", "dealer": "dealer"}.get(
        seller_label.value.casefold() if seller_label else "",
        "unknown",
    )
    label = seller_label or Label("auction card", "", e.section.start)
    claims = [e.claim("seller_type", seller, label)]
    for number, line in e.section.visible():
        if _RESERVED.fullmatch(line):
            claims.append(e.claim("reserve_label", line.rstrip("."), Label("reserve", "", number)))
    return tuple(claims)


def _extract(
    source: AuctionSource,
    _q: CarQuery,
    target: ReadTarget,
    doc: Document,
) -> tuple[Row, ...]:
    _, lines, start = split_product(doc.markdown)
    path = urlsplit(doc.final_url).path
    detail_pattern, venue = {
        "cars_bids": (_CAB_DETAIL, "Cars & Bids"),
        "bat": (_BAT_DETAIL, "Bring a Trailer"),
        "classic": (_CLASSIC_DETAIL_ID, "CLASSIC.COM"),
    }[source.key]

    def key_for(url: str) -> str | None:
        if not url.startswith(f"https://{source.host}/") or "?" in url or "#" in url:
            return None
        match = re.fullmatch(detail_pattern, urlsplit(url).path)
        return match[1] if match else None

    if detail_id := key_for(doc.final_url):
        section = detail_subject(
            lines, start, lambda title: heading_matches_path(title, path), page_title=doc.title
        )
        if section is None:
            return ()
        ref = Ref(
            source=source.key,
            url=target.url,
            read_at=doc.fetched_at,
            locator=f"Auction {detail_id} · line {section.start}",
        )
        row = _lot(Evidence(ref, section), f"{source.key}/{detail_id}", venue, detail=True)
        return (row,) if row else ()
    if source.role(target.url) == "detail" or (
        source.key == "bat" and path.rstrip("/") != "/auctions"
    ):
        return ()
    result: list[Row] = []
    outcomes: dict[str, list[Label]] = {}
    if source.key == "cars_bids":
        for number, line in enumerate(lines, start):
            if (
                (bound := linked_label(line, target.url))
                and (card := key_for(bound[1]))
                and (label := _CAB_OUTCOME.fullmatch(bound[0]))
            ):
                outcomes.setdefault(card, []).append(Label(label[1], label[2], number))
    for block in cards(lines, start, target.url, key_for, unlinked=source.key == "classic"):
        card = key_for(block.link) if block.link else None
        section = replace(block, extra=tuple(outcomes[card])) if card in outcomes else block
        locator = f"Auction {card}" if card else f"Sale card at line {section.start}"
        item_id = card or f"{path.strip('/')}/line-{section.start}"
        ref = Ref(source=source.key, url=target.url, read_at=doc.fetched_at, locator=locator)
        if row := _lot(Evidence(ref, section), f"{source.key}/{item_id}", venue, detail=False):
            result.append(row)
    return tuple(result)


def _bat_live(q: CarQuery) -> str | None:
    if (
        q.kind == "listings"
        and q.effective_market == "enthusiast"
        and q.effective_state == "active"
        and not (q.zip or q.vin)
    ):
        return "https://bringatrailer.com/auctions/"
    return None


def _cab_past(q: CarQuery) -> str | None:
    if q.market != "enthusiast" or q.zip or q.vin:
        return None
    if q.effective_state == "sold" and (
        q.kind == "listings" or (q.kind == "value" and q.effective_topic == "median")
    ):
        return "https://carsandbids.com/past-auctions/"
    return None


CARS_BIDS = AuctionSource(
    "cars_bids",
    "carsandbids.com",
    ((r"/past-auctions/?", "inventory"), (_CAB_DETAIL, "detail")),
    _extract,
    _cab_past,
)
BAT = AuctionSource(
    "bat",
    "bringatrailer.com",
    (
        (r"/auctions/?", "inventory"),
        (_BAT_DETAIL, "detail"),
        (r"/toyota/land-cruiser-fj60/?", "record"),
    ),
    _extract,
    _bat_live,
)
CLASSIC = AuctionSource("classic", "www.classic.com", ((_CLASSIC_INDEX, "record"),), _extract)
