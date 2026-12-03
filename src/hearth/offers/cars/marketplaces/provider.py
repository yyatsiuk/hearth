"""Provider implementations over public Markdown. This module has no reader or network client."""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.marketplaces.addresses import (
    Address,
    address,
    listing_link,
    same_request,
    same_selector,
    search_url,
)
from hearth.offers.cars.marketplaces.card_vins import CardFacts, by_link
from hearth.offers.cars.marketplaces.cards import (
    INACTIVE,
    Card,
    autotrader_detail,
    cards,
    lines,
    prefix,
)
from hearth.offers.cars.marketplaces.coverage import coverage as make_coverage
from hearth.offers.cars.marketplaces.coverage import failure_coverage
from hearth.offers.cars.marketplaces.facts import (
    badge_claims,
    condition_from_card,
    geography,
    geography_claims,
    mileage,
    search_origin,
    seller_type,
    text_parts,
    trim_from_card,
    vins,
)
from hearth.offers.cars.marketplaces.prices import price_claims

_COVERAGE_ONLY = frozenset({"cars_com", "iseecars", "carsforsale", "craigslist"})
_TOTAL = re.compile(
    r"(?:(?:showing )?[0-9,]+\s*(?:-|\u2013|to)\s*[0-9,]+ of )?"
    r"([0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,9})\s+"
    r"(?:(?:matching|used|new) )?(?:cars|vehicles|listings|results)(?: found)?",
    re.I,
)
_ACTION = re.compile(
    r"(?:view (?:vehicle|listing|details)|see (?:details|listing)|vehicle details)", re.I
)
_RECOMMENDED = re.compile(
    r"(?:similar|recommended|related|more) (?:cars|vehicles|listings)(?: near you)?",
    re.I,
)
_PARTNER_KEY = {
    "Carvana": "carvana",
    "Cars.com": "cars_com",
    "Autotrader": "autotrader",
    "TrueCar": "truecar",
    "Autolist": "autolist",
    "CarGurus": "cargurus",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def _vehicle_slug_agrees(source: str, bound: Address, card: Card) -> bool:
    if source not in {"truecar", "hemmings"}:
        return True
    identity = card.identity
    expected = f"{identity.year}-{_slug(identity.make)}-{_slug(identity.model)}"
    path = urlsplit(bound.url).path.rstrip("/").rsplit("/", 1)[-1].lower()
    if source == "truecar":
        return path == expected or path == (bound.listing_id or "").lower()
    trim = _slug(identity.trim or "")
    return path in {f"{expected}-{bound.listing_id}", f"{expected}-{trim}-{bound.listing_id}"}


def _card_address(source: str, card: Card, base: str) -> Address | None:
    link_source = _PARTNER_KEY.get(card.platform or "") if source == "autotempest" else source
    if link_source is None:
        return None
    # A flat action following an unlinked title needs independent VIN evidence.
    found: dict[str, Address] = {}
    observed = vins(text_parts(card.details))
    for line in (card.title, *card.details):
        if line is not card.title and not _ACTION.fullmatch(line.text):
            continue
        for raw in line.links:
            item = listing_link(link_source, raw, base)
            if (
                item
                and _vehicle_slug_agrees(link_source, item, card)
                and (
                    line is card.title
                    or line.indent > card.title.indent
                    or (link_source in {"truecar", "autolist"} and item.listing_id in observed)
                )
            ):
                found[item.url] = item
    return next(iter(found.values())) if len(found) == 1 else None


def _partner(card: Card, base: str) -> Card:
    if card.platform is not None:
        return card
    # The publisher's "Other Results" section identifies the platform on the title link.
    linked = {
        name
        for raw in card.title.links
        for name, key in _PARTNER_KEY.items()
        if listing_link(key, raw, base)
    }
    return replace(card, platform=linked.pop()) if len(linked) == 1 else card


def _subject(source: str, card: Card, found: Address, base: str) -> Address | None:
    bound = _card_address(source, card, base)
    if bound and bound.listing_id != found.listing_id:
        return None
    if source == "autolist" and not (
        found.listing_id in vins(text_parts(card.details)) or card.price_history
    ):
        # Autolist may stay on the same search page even when the fragment names a car.
        return None
    if source == "autotrader" and not (
        bound or card.title.heading == 1 or vins(text_parts(card.details))
    ):
        return None
    return found if _vehicle_slug_agrees(source, found, card) else None


def _vehicle_vin(
    source: str, card: Card, bound: Address, attribute: str | None
) -> tuple[str | None, bool]:
    # A VIN from the card's own attributes counts like one printed on it; two VINs conflict.
    observed = vins(text_parts(card.details)) | ({attribute} if attribute else set())
    linked = source in {"autolist", "truecar"} or (
        source == "autotempest" and card.platform in {"Autolist", "TrueCar"}
    )
    if linked and bound.listing_id:
        if observed - {bound.listing_id}:
            return None, False
        return bound.listing_id, True
    return (next(iter(observed)), True) if len(observed) == 1 else (None, not observed)


def _row(
    q: CarQuery,
    ref: Ref,
    card: Card,
    bound: Address,
    page_origin: str | None,
    *,
    detail: bool,
    outside: tuple[str | None, str | None] = (None, None),
) -> Row | None:
    # `outside` is the VIN and trim the page holds for this card beyond its text.
    text = text_parts(card.details)
    if any(INACTIVE.fullmatch(value) for value in (*text, *text_parts((card.title,)))):
        return None
    vin, consistent = _vehicle_vin(ref.source, card, bound, outside[0])
    if not consistent:
        return None
    ymm = card.identity
    labels = {
        "year": ymm.year,
        "make": ymm.make,
        "model": ymm.model,
        "trim": trim_from_card(card, text) or outside[1],
        "vin": vin,
        "condition": condition_from_card(card, text, ref.source),
        "seller_type": seller_type(text),
        "listing_url": bound.url,
        "sale_state": "active",
        "origin_platform": card.platform if ref.source == "autotempest" else None,
    }
    claims = [
        Claim(field=field, value=value, unit=None, refs=(ref,))
        for field, value in labels.items()
        if value is not None
    ]
    geo = geography(card, ref.source, page_origin, bound.origin_zip)
    claims.extend(geography_claims(geo, card, ref, q))
    if ref.source == "autotrader" and card.beyond_radius and q.zip and q.radius_mi:
        filters = parse_qs(urlsplit(ref.url).query)
        if filters.get("zip") == [q.zip] and filters.get("searchRadius") == [str(q.radius_mi)]:
            if geo.origin is None:
                claims.append(Claim(field="origin_zip", value=q.zip, unit=None, refs=(ref,)))
            claims.append(
                Claim(field="beyond_requested_radius", value=True, unit=None, refs=(ref,))
            )
    claims.extend(mileage(card, ref, prose=detail and ref.source == "autotrader"))
    prices = price_claims(card, ref)
    claims.extend(prices)
    ask_refs = next((claim.refs for claim in prices if claim.field == "ask_usd"), ())
    claims.extend(badge_claims(text, ref, ask_refs))
    return Row(key=ref.locator.split(";")[0], kind="listing", refs=(ref,), claims=tuple(claims))


def _key(source: str, bound: Address) -> str:
    if source == "autotempest":
        return f"{source}/{urlsplit(bound.url).netloc.removeprefix('www.')}/{bound.listing_id}"
    return f"{source}/{bound.listing_id}"


def _total(before: tuple[str, ...]) -> int | None:
    totals = {int(m[1].replace(",", "")) for value in before if (m := _TOTAL.fullmatch(value))}
    return next(iter(totals)) if len(totals) == 1 else None


def _needs_scope(row: Row, q: CarQuery) -> bool:
    claims = {claim.field: claim.value for claim in row.claims}
    return bool(
        q.zip
        and (
            claims.get("origin_zip") != q.zip
            or (q.radius_mi is not None and "distance_mi" not in claims)
        )
    )


def _notes(q: CarQuery, rows: tuple[Row, ...], unbound: int, beyond: int) -> list[str]:
    notes = []
    if unbound:
        notes.append(f"{unbound} card(s) unbound, inactive or identity-conflicted")
    if missing := sum(_needs_scope(row, q) for row in rows):
        notes.append(f"{missing} card(s) lack verified scope from the requested ZIP")
    if beyond:
        notes.append(f"{beyond} card(s) labelled Beyond Radius")
    if q.miles and any(
        c.field == "miles" and "rounded" in (c.qualifier or "") for r in rows for c in r.claims
    ):
        notes.append("rounded mileage may leave a bound unverified")
    fields = (
        (q.miles, "miles", "mileage"),
        (q.price_usd, "ask_usd", "cash price"),
        (q.trim, "trim", "trim"),
        (q.effective_market == "used", "condition", "condition"),
    )
    for active, field, label in fields:
        if active and any(all(claim.field != field for claim in row.claims) for row in rows):
            notes.append(f"{label} unverified on some cards")
    return notes


_DUPLICATE_FIELDS = frozenset(
    {
        "year",
        "make",
        "model",
        "trim",
        "condition",
        "vin",
        "location",
        "miles",
        "ask_usd",
        "origin_zip",
        "distance_mi",
        "fee_basis",
        "tax_basis",
    }
)


def _card_conflicts(rows: list[Row]) -> bool:
    previous: dict[str, set[object]] = {}
    for row in rows:
        values: dict[str, set[object]] = {}
        for claim in row.claims:
            if claim.field in _DUPLICATE_FIELDS:
                observed: object = (
                    (claim.value, claim.qualifier) if claim.field == "miles" else claim.value
                )
                values.setdefault(claim.field, set()).add(observed)
        if any(key in previous and previous[key] != found for key, found in values.items()):
            return True
        previous.update(values)
    return False


@dataclass(frozen=True, slots=True)
class _Observation:
    key: str | None
    row: Row | None
    beyond_radius: bool
    unavailable: bool = False


def _observations(
    q: CarQuery,
    ref: Ref,
    seen: Iterator[Card],
    landed: Address,
    origin: str | None,
    facts: CardFacts,
) -> Iterator[_Observation]:
    vins, trims = dict(facts.vins), dict(facts.trims)
    detail = landed.listing_id is not None
    for observation in seen:
        card = _partner(observation, landed.url) if ref.source == "autotempest" else observation
        if detail:
            bound = _subject(ref.source, card, landed, landed.url)
        else:
            bound = _card_address(ref.source, card, landed.url)
        if bound:
            key = _key(ref.source, bound)
            locator = f"{key}; {card.platform} Results" if card.platform else key
            card_ref = ref.model_copy(update={"locator": locator})
            yield _Observation(
                key,
                _row(
                    q,
                    card_ref,
                    card,
                    bound,
                    origin,
                    detail=detail,
                    outside=(vins.get(bound.url), trims.get(bound.url)),
                ),
                card.beyond_radius,
                any(INACTIVE.fullmatch(value) for value in text_parts((card.title, *card.details))),
            )
        else:
            yield _Observation(None, None, card.beyond_radius)
        if detail:
            break  # Recommendations on a detail can never stand for the subject.


def _deduplicate(observations: tuple[_Observation, ...]) -> tuple[tuple[Row, ...], int]:
    groups: dict[str, list[_Observation]] = defaultdict(list)
    for item in observations:
        if item.key:
            groups[item.key].append(item)
    selected: list[Row] = []
    conflicts = 0
    for group in groups.values():
        rows = [item.row for item in group if item.row is not None]
        if not rows:
            continue
        if (
            len(rows) != len(group)
            or len({item.beyond_radius for item in group}) > 1
            or _card_conflicts(rows)
        ):
            conflicts += 1
            continue
        selected.append(max(rows, key=lambda row: len(row.claims)))
    return tuple(selected), conflicts


def _inventory_rows(q: CarQuery, target: ReadTarget, doc: Document, landed: Address) -> Batch:
    data = lines(doc.markdown)
    before = prefix(data, q)
    if landed.listing_id and any(
        INACTIVE.fullmatch(line.text) or _RECOMMENDED.fullmatch(line.text.rstrip(":"))
        for line in before
    ):
        coverage = make_coverage(
            doc, target, status="empty", reason="No active subject before other listings."
        )
        return Batch(rows=(), coverage=(coverage,))
    origin = search_origin(before)
    if landed.origin_zip and origin != landed.origin_zip:
        origin = None  # A conflicting filter echo cannot qualify a distance.
    ref = Ref(
        source=target.source, url=target.url, read_at=doc.fetched_at, locator="vehicle listing"
    )
    detail = (
        autotrader_detail(data, q) if target.source == "autotrader" and landed.listing_id else None
    )
    subjects = iter((detail,)) if detail is not None else cards(data, q)
    observations = tuple(_observations(q, ref, subjects, landed, origin, by_link(doc)))
    found, conflicts = _deduplicate(observations)
    unavailable = tuple(dict.fromkeys(o.key for o in observations if o.unavailable and o.key))
    found = tuple(r for r in found if r.key not in unavailable)
    unbound = sum(item.row is None for item in observations)
    beyond = len({item.key for item in observations if item.beyond_radius and item.key})
    notes = _notes(q, found, unbound, beyond)
    if conflicts:
        notes.append(f"{conflicts} duplicate listing ID(s) withheld for conflicting card evidence")
    reason = ". ".join(notes) + "." if notes else "Read linked public listing evidence."
    if not found and not notes:
        reason = "No usable listing rows in this read."
    coverage = make_coverage(
        doc,
        target,
        status=("partial" if notes else "ok") if found else "empty",
        reason=reason,
        total=_total(text_parts(before)),
    )
    return Batch(rows=found, coverage=(coverage,), unavailable_keys=unavailable)


@dataclass(frozen=True, slots=True)
class InventoryProvider:
    key: str

    def matches(self, url: str) -> bool:
        accepted = address(self.key, url)
        return accepted is not None and not (
            accepted.listing_id and self.key in {"cars_com", "hemmings"}
        )

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        if q.urls or q.kind != "listings" or q.effective_state != "active" or q.vin:
            return ()
        if (url := search_url(self.key, q)) and self.matches(url):
            return (ReadTarget(source=self.key, url=url, role="inventory"),)
        return ()

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        # Report against the approved, sanitized requested URL, even when a wall redirects.
        requested = address(self.key, target.url)
        if requested is None or not self.matches(target.url) or target.source != self.key:
            return Batch(rows=(), coverage=())
        target = ReadTarget(source=self.key, url=requested.url, role=target.role)
        if coverage := failure_coverage(doc, target):
            return Batch(rows=(), coverage=(coverage,))
        return self._success(q, target, doc, requested)

    def _success(self, q: CarQuery, target: ReadTarget, doc: Document, requested: Address) -> Batch:
        landed = address(self.key, doc.final_url)
        initial = address(self.key, doc.url)
        if (
            initial is None
            or not same_request(requested, initial)
            or landed is None
            or not same_selector(self.key, requested, landed)
        ):
            coverage = make_coverage(
                doc,
                target,
                status="partial",
                reason="The read did not land on the verified public address form.",
            )
        elif doc.fetched_at.utcoffset() is None:
            coverage = make_coverage(
                doc, target, status="error", reason="Read timestamp has no timezone."
            )
        elif not doc.markdown.strip():
            coverage = make_coverage(
                doc, target, status="empty", reason="No usable page text was read."
            )
        elif self.key in _COVERAGE_ONLY:
            coverage = make_coverage(
                doc,
                target,
                status="partial",
                reason="This public form has no verified offer projection.",
            )
        else:
            return _inventory_rows(q, target, doc, landed)
        return Batch(rows=(), coverage=(coverage,))
