"""Enthusiast auction results. Each amount must be attached to its publisher's sale label."""

import re
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.privacy import contact_path, mentions_private_name

from ._bat_state import CompletedAuctions
from ._evidence import Evidence, heading_matches_path, location, make_row
from ._markdown import Label, cards, detail_subject, linked_label, split_product
from ._outcomes import _RESERVED, closing_claims, running_claims
from ._provider import _CAB_MODEL_SEARCH, AuctionSource, model_slug

_CAB_DETAIL = r"/auctions/([A-Za-z0-9]{8})/[a-z0-9]+(?:-[a-z0-9]+)*/?"
_CAB_SEARCH = r"/search\?q=[a-z0-9]+(?:[+_-][a-z0-9]+)*"
_CAB_TRACKING = re.compile(r"\?ss_id=[0-9a-fA-F-]{36}&ref=(?:pr|lr)_\d+_\d+$")
_CAB_OUTCOME = re.compile(r"^(?:Featured)?(Sold After for|Sold for|Bid to)\s+(\$.+)$")
_CAB_LIVE = re.compile(r"^(?:Featured)?Time Left(.{0,40}?)Bid(\$[\d,]+)$", re.I)
_BAT_DETAIL = r"/listing/([a-z0-9]+(?:-[a-z0-9]+)*)/?"
_BAT_MODELS = r"/(?:bmw/(?:m3|e46-m3)|mazda/(?:miata|n[abcd]-mx-5-miata))/?"
_CLASSIC_INDEX = r"/m(?:/[a-z0-9-]+){2,4}/?(?:\?status=sold)?"
_CLASSIC_DETAIL_ID = r"/veh/[A-Za-z0-9-]+-([A-Za-z0-9]{6,12})/?"
_ODOMETER = r"(?:\d{1,3}(?:,\d{3})+|\d{1,7}|\d{1,3}(?:\.\d)?k)"
_CAB_MILES = re.compile(
    rf"(?:^(?:No Reserve )?|,\s+)(?P<display>(?P<amount>{_ODOMETER})\s+miles?)(?=,|$)",
    re.I,
)
_CLASSIC_MILES = re.compile(
    rf"^(?:{_ODOMETER}\s+km \()?(?P<display>(?P<amount>{_ODOMETER})\s+mi)\)?(?: TMU)?$",
    re.I,
)
_VENUES = {
    "Bring a Trailer",
    "Cars & Bids",
    "Mecum",
    "Barrett-Jackson",
    "RM Sotheby's",
    "Collecting Cars",
    "PCARMARKET",
}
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
    names = e.person_names()
    for number, line in e.section.visible():
        for part in line.split(" · "):
            if part in {"USA", "United States", "Canada"}:
                country = Label("displayed country", part, number)
            if e.ref.source != "classic" or mentions_private_name(part, names):
                continue
            # CLASSIC's result cards display a city with an explicit country suffix.
            if re.search(r", (?:USA|United States|Canada)$", part) and (geo := location(part)):
                label = Label("displayed vehicle location", "", number)
                return (e.claim("location", geo[0], label), e.claim("country", geo[1], label))
            if re.fullmatch(r"[A-Za-z .'-]+, (CAN|BEL|DEU)", part):
                return (
                    e.claim("country", part[-3:], Label("displayed location country", "", number)),
                )
    if country:
        return (e.claim("country", "CA" if country.value == "Canada" else "US", country),)
    return ()


def _card_mileage(e: Evidence) -> tuple[Claim, ...]:
    pattern = {"cars_bids": _CAB_MILES, "classic": _CLASSIC_MILES}.get(e.ref.source)
    if pattern is None or e.odometer(indicated=False):
        return ()
    found = [
        (number, line, match)
        for number, line in e.section.visible()
        for match in pattern.finditer(line)
    ]
    # The marketplace's compact mileage may be rounded. Only an unambiguous token is usable.
    if len(found) != 1:
        return ()
    number, line, match = found[0]
    token = match["amount"].lower().replace(",", "")
    amount = int(Decimal(token[:-1]) * 1000) if token.endswith("k") else int(token)
    qualifier = match["display"] if token.endswith("k") else None
    observed = Label("displayed mileage", "", number)
    if line.endswith(" TMU"):
        return (
            e.claim("miles", amount, observed, unit="mi", qualifier=f"{match['display']} TMU"),
            e.claim("odometer_qualifier", "TMU", observed),
        )
    return (e.claim("miles", amount, observed, unit="mi", qualifier=qualifier),)


def _lot(e: Evidence, key: str, venue: str, *, detail: bool) -> Row | None:
    if not e.identity():
        return None
    main = replace(e, section=e.section.before(_NARRATIVE), excluded_names=e.person_names())
    outcome = closing_claims(main, e if detail else None) or running_claims(main)
    if not outcome and not (detail and e.ref.source == "cars_bids"):
        return None
    if e.ref.source == "classic":
        if not any(c.field == "sold_price_usd" for c in outcome):
            return None
        # The market's sold filter also includes dealer transactions marked Fixed-price.
        if any(line.casefold() == "fixed-price" for _, line in main.section.visible()):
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
            *(_card_mileage(main) if not detail else ()),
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
    for reserve in e.section.labels("Reserve Status"):
        if _RESERVED.fullmatch(reserve.value):
            claims.append(e.claim("reserve_label", reserve.value.rstrip(".!"), reserve))
    for number, line in e.section.visible():
        if _RESERVED.fullmatch(line):
            claims.append(e.claim("reserve_label", line.rstrip(".!"), Label("reserve", "", number)))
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
        if source.key == "cars_bids":
            url = _CAB_TRACKING.sub("", url)
        if not url.startswith(f"https://{source.host}/") or "?" in url or "#" in url:
            return None
        path = urlsplit(url).path
        if contact_path(path):
            return None
        match = re.fullmatch(detail_pattern, path)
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
        row = _lot(
            Evidence(ref, replace(section, link=target.url)),
            f"{source.key}/{detail_id}",
            venue,
            detail=True,
        )
        return (row,) if row else ()
    if source.role(target.url) == "detail":
        return ()

    outcomes: dict[str, list[Label]] = {}
    if source.key == "cars_bids":
        for number, line in enumerate(lines, start):
            bound = linked_label(line, target.url)
            if not bound or not (card := key_for(bound[1])):
                continue
            if label := _CAB_OUTCOME.fullmatch(bound[0]):
                outcomes.setdefault(card, []).append(Label(label[1], label[2], number))
            elif bid := _CAB_LIVE.fullmatch(bound[0]):
                outcomes.setdefault(card, []).extend(
                    (
                        Label("Current Bid", bid[2], number),
                        Label("Time Remaining", f"{bid[1]} left", number),
                    )
                )
    result: list[Row] = []
    for block in cards(lines, start, target.url, key_for, unlinked=source.key == "classic"):
        card = key_for(block.link) if block.link else None
        section = replace(block, extra=tuple(outcomes[card])) if card in outcomes else block
        if source.key == "cars_bids" and section.link:
            section = replace(section, link=_CAB_TRACKING.sub("", section.link))
        locator = f"Auction {card}" if card else f"Sale card at line {section.start}"
        item_id = card or f"{path.strip('/')}/line-{section.start}"
        ref = Ref(source=source.key, url=target.url, read_at=doc.fetched_at, locator=locator)
        if row := _lot(Evidence(ref, section), f"{source.key}/{item_id}", venue, detail=False):
            # Cars & Bids titles print the body ("2003 BMW M3 Convertible"); keep it on the row.
            if isinstance(doc, CompletedAuctions) or source.key == "cars_bids":
                title = Claim(field="auction_title", value=section.title, refs=(ref,), unit=None)
                row = row.model_copy(update={"claims": (*row.claims, title)})
            result.append(_title_trim(_q, row, section.title, ref))
    return tuple(result)


_TITLE_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _title_trim(q: CarQuery, row: Row, title: str, ref: Ref) -> Row:
    """An auction's trim selector is words of its lot title ("6-Speed", "Coupe")."""
    # Lot titles carry body and gearbox ("2003 BMW M3 Coupe 6-Speed") but rarely a trim.
    wanted = _TITLE_WORD.findall((q.trim or "").casefold())
    if not wanted or any(c.field == "trim" for c in row.claims):
        return row
    if not set(wanted) <= set(_TITLE_WORD.findall(title.casefold())):
        return row
    source = ref.model_copy(update={"locator": f"{ref.locator} · lot title"})
    claim = Claim(
        field="trim", value=q.trim, refs=(source,), unit=None, qualifier="words in the lot title"
    )
    return row.model_copy(update={"claims": (*row.claims, claim)})


def _enthusiast(q: CarQuery) -> bool:
    return q.effective_market == "enthusiast" and q.vin is None


def _bat_route(q: CarQuery) -> str | None:
    if q.kind != "listings" or not _enthusiast(q):
        return None
    make, model = (part.casefold() if part else "" for part in (q.make, q.model))
    routes = {("bmw", "m3"): "bmw/m3", ("mazda", "miata"): "mazda/miata"}
    if route := routes.get((make, model)):
        return f"https://bringatrailer.com/{route}/"
    if q.effective_state == "active" and not (q.make or q.model):
        return "https://bringatrailer.com/auctions/"
    return None


def _closed(q: CarQuery) -> bool:
    return q.effective_state == "sold" and (
        q.kind == "listings" or (q.kind == "value" and q.effective_topic == "median")
    )


def _cab_route(q: CarQuery) -> str | None:
    if not _enthusiast(q):
        return None
    if not (q.kind == "listings" or _closed(q)):
        return None
    if q.make and q.model and model_slug(q.make) and model_slug(q.model):
        terms = f"{q.make.lower()} {q.model.lower()}".replace(" ", "+")
        return f"https://carsandbids.com/search?q={terms}"
    return "https://carsandbids.com/past-auctions/" if _closed(q) and not q.make else None


def _classic_route(q: CarQuery) -> str | None:
    if (
        _enthusiast(q)
        and _closed(q)
        and (q.make or "").casefold() == "porsche"
        and q.model == "911"
    ):
        return "https://www.classic.com/m/porsche/911/?status=sold"
    return None


def _cab_notes(q: CarQuery, doc: Document) -> tuple[str, int | None]:
    heading = "Auctions" if q.effective_state == "active" else "Results"
    match = re.search(rf"^## {heading} \((\d[\d,]{{0,12}})\)$", doc.markdown, re.M)
    return "", int(match[1].replace(",", "")) if match else None


def _bat_notes(_q: CarQuery, doc: Document) -> tuple[str, int | None]:
    if doc.markdown and re.fullmatch(_BAT_MODELS, urlsplit(doc.final_url).path):
        return (
            "Public model page did not yield matching completed auction cards "
            "in its visible or embedded data.",
            None,
        )
    return "", None


CARS_BIDS = AuctionSource(
    "cars_bids",
    "carsandbids.com",
    (
        (r"/past-auctions/?", "inventory"),
        (_CAB_SEARCH, "inventory"),
        (_CAB_MODEL_SEARCH, "inventory"),
        (_CAB_DETAIL, "detail"),
    ),
    _extract,
    _cab_route,
    _cab_notes,
)
BAT = AuctionSource(
    "bat",
    "bringatrailer.com",
    (
        (r"/auctions/?", "inventory"),
        (_BAT_MODELS, "inventory"),
        (_BAT_DETAIL, "detail"),
        (r"/toyota/land-cruiser-fj60/?", "record"),
    ),
    _extract,
    _bat_route,
    _bat_notes,
)
CLASSIC = AuctionSource(
    "classic", "www.classic.com", ((_CLASSIC_INDEX, "record"),), _extract, _classic_route
)
