"""Turn a first-attempt retail Document into dated observations on visible vehicles."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin

from pydantic import ValidationError

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Coverage, ReadTarget, Ref, Row
from hearth.offers.cars.dealers.addresses import Address, Source, address, model_slug, slug, targets
from hearth.offers.cars.dealers.cards import LINK, Card, cards, plain
from hearth.offers.cars.dealers.fields import NUMBER, claim, identifiers, mileage, vehicle_fields
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.vin import normalize_vin

type PriceReader = Callable[[Card, Ref], tuple[Claim, ...]]
_WALL = re.compile(
    r"(?:verification failed|verify (?:that )?you are (?:a )?human|"
    r"access denied|checking your browser|press (?:and|&) hold|"
    r"confirm (?:that )?you(?:'re| are) (?:a )?human|just a moment\.\.\.)",
    re.I,
)
_TOTAL = re.compile(
    rf"(?:(?:Showing\s+\d+\s*[-\u2013]\s*\d+\s+of|All)\s+)?"
    rf"({NUMBER})\s+(?:cars|vehicles|results|matches)(?:\s+(?:found|matching))?",
    re.I,
)


def _failure(doc: Document, coverage: Coverage) -> Coverage | None:
    if note := limit_note(doc):
        return coverage.model_copy(
            update={"status": note.status, "reason": note.reason, "human_action": note.action}
        )
    if doc.http_status == 402 or (doc.block and doc.block.kind == "paywall"):
        return coverage.model_copy(update={"status": "paywall", "reason": "Paid access required."})
    if (
        doc.status in {"blocked", "login_wall", "consent_wall"}
        or doc.http_status in {401, 403}
        or _WALL.search((doc.title or "") + "\n" + doc.markdown[:2000])
    ):
        return coverage.model_copy(
            update={
                "status": "refused",
                "reason": "Public read refused.",
                "human_action": "Open this public page in your browser.",
            }
        )
    if doc.status == "unsupported":
        return coverage.model_copy(update={"status": "unsupported", "reason": "Unreadable format."})
    if not doc.ok or (doc.http_status is not None and doc.http_status >= 400):
        status = "not_found" if doc.status == "not_found" or doc.http_status == 404 else "error"
        return coverage.model_copy(update={"status": status, "reason": "No readable vehicle page."})
    return None


def _total(doc: Document) -> int | None:
    for line in doc.markdown.splitlines():
        s = plain(line)
        if re.search(r"\b(?:19|20)\d{2}\s+[A-Z]", s):
            break
        if match := _TOTAL.fullmatch(s):
            return int(match[1].replace(",", ""))
    return None


def _card_url(source: Source, card: Card, base: str) -> str | None:
    # Only the vehicle heading's own anchor can identify its detail page.
    urls: set[str] = set()
    for match in LINK.finditer(card.heading):
        if not re.search(rf"\b{card.car.year}\b", match[1]):
            continue
        try:
            url = ReadTarget(source=source, url=urljoin(base, match[2]), role="detail").url
        except (ValidationError, ValueError):
            continue
        found = address(source, url)
        if found and found.role == "detail":
            if found.make and not _same_lithia_car(found, card):
                continue
            urls.add(url)
        elif source == "autonation" and _auto_vin(url):
            urls.add(url)
    return urls.pop() if len(urls) == 1 else None


def _auto_vin(url: str) -> str | None:
    m = re.fullmatch(r"https://www\.autonation\.com/cars/([A-HJ-NPR-Z0-9]{17})", url, re.I)
    return normalize_vin(m[1]) if m else None


def _same_lithia_car(route: Address, card: Card) -> bool:
    return (
        slug(route.make) == slug(card.car.make)
        and route.year == card.car.year
        and model_slug(route.model) == model_slug(card.car.model)
    )


@dataclass(frozen=True)
class _Offer:
    row: Row
    follow: ReadTarget | None = None


def _offer(
    source: Source, route: Address, card: Card, ref: Ref, prices: PriceReader, locator: str
) -> _Offer | None:
    url = ref.url if route.role == "detail" else _card_url(source, card, ref.url)
    item = address(source, url) if url else None
    if source == "lithia" and item and url and not _same_lithia_car(item, card):
        return None
    linked_vin = _auto_vin(url) if source == "autonation" and url else None
    linked_stock = item.item if item and source == "carmax" else None
    ids = identifiers(card, linked_vin=linked_vin, linked_stock=linked_stock)
    if ids is None:
        return None
    vin, stock = ids
    ident = (item.item if item else None) or stock or (url if linked_vin else None)
    anonymous = not ident
    if not ident:
        # A unique Carvana card can support its own price history without identifying a VDP.
        # Use its visible locator on this dated index only; never join two cars on YMM/miles.
        if not locator:
            return None
        ident = locator
    ref = ref.model_copy(
        update={"locator": f"{'card' if route.role == 'inventory' else 'vehicle'} {ident}"}
    )
    parsed = prices(card, ref)
    if anonymous and not any(c.field == "ask_usd" for c in parsed):
        return None
    key = f"{source}/{ident}" if not anonymous else f"{ref.url}#{ref.read_at.isoformat()}/{ident}"
    facts = list(vehicle_fields(card, ref))
    if url:
        facts.append(claim(ref, "listing_url", url))
    if stock:
        facts.append(claim(ref, "stock_id", stock))
    if vin:
        facts.append(claim(ref, "vin", vin, qualifier="vehicle link" if linked_vin else None))
    follow = None
    if route.role == "inventory" and item and url and not any(c.field == "ask_usd" for c in parsed):
        follow = ReadTarget(source=source, url=url, role="detail")
    return _Offer(Row(key=key, kind="listing", refs=(ref,), claims=(*facts, *parsed)), follow)


def _index_locator(card: Card) -> str:
    readings = {value for value, _ in mileage(card.lines)}
    if len(readings) != 1:
        return ""
    car = card.car
    return f"{car.year} {car.make} {car.model} {car.trim} · {readings.pop():,} mi"


def _offers(
    source: Source, route: Address, q: CarQuery, ref: Ref, doc: Document, prices: PriceReader
) -> tuple[_Offer, ...]:
    # Count visible subjects before checking for a price. Even an unpriced or linked
    # lookalike makes a heading/mileage locator ambiguous on an unlinked Carvana card.
    loose_cards = source == "carvana" and route.role == "inventory"
    items = [(card, _index_locator(card) if loose_cards else "") for card in cards(doc, route, q)]
    counts = Counter(locator.casefold() for _, locator in items)
    offers = []
    for card, locator in items:
        unique = locator if counts[locator.casefold()] == 1 else ""
        if offer := _offer(source, route, card, ref, prices, unique):
            offers.append(offer)
    return tuple(offers)


@dataclass(frozen=True)
class RetailProvider:
    key: Source
    prices: PriceReader

    def matches(self, url: str) -> bool:
        return address(self.key, url) is not None

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        return targets(self.key, q)

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        coverage = Coverage(
            source=self.key, url=target.url, read_at=doc.fetched_at, status="ok", reason=""
        )
        if failure := _failure(doc, coverage):
            return Batch(rows=(), coverage=(failure,))
        route, requested = address(self.key, doc.final_url), address(self.key, target.url)
        if (
            target.source != self.key
            or not route
            or not requested
            or route.role != requested.role
            or route.year != requested.year
            or route.item != requested.item
            or route.make.lower() != requested.make.lower()
            or model_slug(route.model) != model_slug(requested.model)
        ):
            return Batch(
                rows=(),
                coverage=(
                    coverage.model_copy(
                        update={
                            "status": "unsupported",
                            "reason": "Read did not land on the selected public vehicle route.",
                        }
                    ),
                ),
            )
        ref = Ref(source=self.key, url=doc.final_url, read_at=doc.fetched_at, locator="vehicle")
        offers = _offers(self.key, route, q, ref, doc, self.prices)
        reason = []
        if route.origin:
            reason.append(f"Source search origin {route.origin}.")
        if route.role == "inventory" and q.zip and self.key != "carvana":
            reason.append(
                "Pickup or delivery alone does not establish stock within the requested area."
            )
        if not offers:
            reason.append("No identifiable matching vehicle on this read.")
            if self.key == "carvana" and route.role == "inventory":
                reason.append("Visible cards without a vehicle link cannot establish an offer.")
        total = _total(doc) if route.role == "inventory" else None
        status = "ok" if offers else "partial" if doc.markdown.strip() else "empty"
        return Batch(
            rows=tuple(o.row for o in offers),
            coverage=(
                coverage.model_copy(
                    update={"source_total": total, "status": status, "reason": " ".join(reason)}
                ),
            ),
            followups=tuple(dict.fromkeys(o.follow for o in offers if o.follow)),
        )
