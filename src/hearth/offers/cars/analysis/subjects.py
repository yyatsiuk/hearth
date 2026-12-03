"""Resolve a named offer and construct its local comparable search."""

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

from hearth.offers.cars.contracts import Batch, CarQuery, Provider, ReadTarget, Row
from hearth.offers.cars.dealers.addresses import MAKES, Source
from hearth.offers.cars.dealers.addresses import address as retail_address
from hearth.offers.cars.marketplaces.addresses import address as marketplace_address
from hearth.offers.cars.vin import join_vin

from .evidence import (
    claims,
    combine,
    compatible_identity,
    identity,
    label,
    labels,
    mileage_interval,
    norm,
    numeric,
)
from .selection import price

_MARKETPLACES = frozenset({"autotrader", "truecar", "autolist", "cargurus", "autotempest"})
_RETAIL: dict[str, Source] = {"lithia": "lithia", "carvana": "carvana", "carmax": "carmax"}
_LOCAL = ("autotrader", "truecar", "autotempest")
_FALLBACK_FIELDS = frozenset({"origin_zip", "distance_mi", "location", "location_zip", "country"})


@dataclass(frozen=True, slots=True)
class Selector:
    target: ReadTarget | None = None
    vin: str | None = None
    # A remembered inventory page whose card stands for a listing address that is not read.
    card_from: str | None = None


def _normalized(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}?{parts.query}#{parts.fragment}"


def _listing_id(source: str, url: str) -> str | None:
    if source in _MARKETPLACES:
        item = marketplace_address(source, url, card_link=True)
        return item.listing_id if item else None
    if key := _RETAIL.get(source):
        selected = retail_address(key, url)
        return selected.item if selected and selected.role == "detail" else None
    return None


def inventory(target: ReadTarget) -> bool:
    if target.source in _MARKETPLACES:
        match = marketplace_address(target.source, target.url)
        return match is not None and not match.listing_id
    if key := _RETAIL.get(target.source):
        item = retail_address(key, target.url)
        return item is not None and item.role == "inventory"
    return target.role == "inventory"


def _direct(s: Selector, row: Row) -> bool:
    target = s.target
    return target is not None and any(
        ref.source == target.source and _normalized(ref.url) == _normalized(target.url)
        for ref in row.refs
    )


def _fallback(s: Selector, row: Row) -> bool:
    target = s.target
    if target is None:
        return s.vin is not None and identity(row) == join_vin(s.vin) and identity(row) is not None
    item = _listing_id(target.source, target.url)
    if s.card_from is not None:
        links = tuple(str(c.value) for c in claims(row, "listing_url"))
        return any(ref.url == s.card_from for ref in row.refs) and any(
            _normalized(link) == _normalized(target.url)
            or (item is not None and _listing_id(target.source, link) == item)
            for link in links
        )
    if item is None or not any(ref.source == target.source for ref in row.refs):
        return False
    return _matches_link(row, target.source, item) or (
        target.source in {"truecar", "autolist"}
        and identity(row) == join_vin(item)
        and identity(row) is not None
    )


def _matches_link(row: Row, source: str, item: str) -> bool:
    return any(_listing_id(source, str(c.value)) == item for c in claims(row, "listing_url"))


def _originating_card(target: ReadTarget | None, row: Row) -> bool:
    if target is None or not row.refs or row.refs[0].source != "autotempest":
        return False
    platform = label(row, "origin_platform")
    item = _listing_id(target.source, target.url)
    return bool(
        platform and platform == target.source and item and _matches_link(row, target.source, item)
    )


def _complete(row: Row, additional: tuple[Row, ...]) -> Row:
    fields = {claim.field for claim in row.claims}
    readings = tuple(
        span for c in claims(row, "miles") if (span := mileage_interval(c)) is not None
    )
    extras = tuple(
        c
        for other in additional
        for c in other.claims
        if c.field not in fields
        or (
            c.field == "miles"
            and (span := mileage_interval(c)) is not None
            and readings
            and all(span[1] < lo or span[0] > hi for lo, hi in readings)
        )
    )
    locations = labels(row, "location")
    if locations and any(
        labels(other, "location") and labels(other, "location") != locations for other in additional
    ):
        extras = tuple(c for c in extras if c.field not in _FALLBACK_FIELDS)
    return row.model_copy(update={"claims": tuple(dict.fromkeys((*row.claims, *extras)))})


def resolve(selector: Selector, batches: tuple[Batch, ...]) -> Row | None:
    rows = tuple(
        row
        for batch in batches
        for row in batch.rows
        if row.kind in {"listing", "lot"}
        and (selector.vin is None or identity(row, checksum=False) == selector.vin)
    )
    direct = tuple(row for row in rows if _direct(selector, row))
    if len(direct) > 1 or (selector.target and not selector.vin and inventory(selector.target)):
        return None
    cards = tuple(row for row in rows if row not in direct and _fallback(selector, row))
    if direct:
        row = direct[0]
        vin = identity(row, checksum=False)
        compatible = tuple(
            card
            for card in rows
            if card is not row and (card in cards or _originating_card(selector.target, card))
            if (
                (not vin or not claims(card, "vin") or identity(card, checksum=False) == vin)
                and all(
                    not labels(card, f) or labels(card, f) == labels(row, f)
                    for f in ("make", "model")
                )
                and numeric(card, "year") == numeric(row, "year")
            )
        )
        return _complete(row, compatible)
    if (
        cards
        and compatible_identity(cards)
        and (
            len(cards) == 1
            or (identity(cards[0]) is not None and len({identity(r) for r in cards}) == 1)
        )
    ):
        return combine(cards)
    return None


def _as_seen(row: Row | None, field: str) -> str | None:
    if row is not None and (known := label(row, field)):
        return next(
            c.value
            for c in claims(row, field)
            if isinstance(c.value, str) and norm(c.value) == known
        )
    return None


def origin(q: CarQuery, row: Row | None) -> str | None:
    if q.zip or row is None:
        return q.zip
    return next(
        (
            zip_code
            for field in ("vehicle_zip", "location_zip")
            if ((zip_code := label(row, field)) and re.fullmatch(r"[0-9]{5}", zip_code))
        ),
        None,
    )


def _url_identity(selector: Selector) -> tuple[str | None, str | None, int | None]:
    if not (target := selector.target):
        return None, None, None
    if target.source == "truecar" and _listing_id(target.source, target.url):
        slug = urlsplit(target.url).path.rstrip("/").rsplit("/", 1)[-1]
        year, _, vehicle = slug.partition("-")
        for make in MAKES:
            prefix = make.casefold().replace(" ", "-") + "-"
            if vehicle.casefold().startswith(prefix) and year.isascii() and year.isdecimal():
                return make, vehicle[len(prefix) :].replace("-", " "), int(year)
    if target.source == "lithia" and (route := retail_address("lithia", target.url)):
        return route.make or None, route.model.replace("-", " ") or None, route.year
    return None, None, None


def search(
    q: CarQuery, selector: Selector, row: Row | None, *, wide: bool = False
) -> CarQuery | None:
    url_make, url_model, url_year = _url_identity(selector)
    make = _as_seen(row, "make") or q.make or url_make
    model = _as_seen(row, "model") or q.model or url_model
    if not make or not model or (row is not None and row.kind == "lot"):
        return None
    year = numeric(row, "year") if row is not None else None
    center = int(year) if year is not None and year == int(year) else url_year
    wide = wide or supports_market(q)
    offset = 3 if wide else 1
    years = (max(1886, center - offset), center + offset) if center is not None else q.years
    radius = 200 if wide else min(200, q.radius_mi or 50)
    zip_code = origin(q, row)
    return CarQuery(
        kind="listings",
        make=make,
        model=model,
        years=years,
        zip=zip_code,
        place=q.place,
        radius_mi=radius if zip_code else None,
        market=q.market or "used",
    )


def prior_search(
    selector: Selector, q: CarQuery, providers: dict[str, Provider]
) -> tuple[ReadTarget, ...]:
    if not (target := selector.target) or inventory(target):
        return ()
    if target.source == "autolist" and _listing_id(target.source, target.url):
        parts = urlsplit(target.url)
        fragment = urlencode(
            [(key, val) for key, val in parse_qsl(parts.fragment) if key != "vin"],
            safe="[]:,",
        )
        url = parts._replace(fragment=fragment).geturl()
        return (ReadTarget(source=target.source, url=url, role="inventory"),)
    query = search(q, selector, None)
    if query is None or query.years is None or target.source not in (*_LOCAL, *_RETAIL):
        return ()
    return providers[target.source].targets(query)


def sources(
    q: CarQuery, selector: Selector, providers: dict[str, Provider], *, finding: bool
) -> tuple[ReadTarget, ...]:
    local = tuple(key for key in _LOCAL if key in providers)
    primary = selector.target.source if selector.target else ""
    if primary not in local and not finding:
        primary = ""
    order = tuple(
        dict.fromkeys(
            (*((primary,) if primary in providers else ()), *local, *(_RETAIL if finding else ()))
        )
    )
    return tuple(
        t
        for key in order
        if key in providers
        for t in providers[key].targets(q)
        if t.role == "inventory" and (finding or key in local or key == primary)
    )


def supports_market(q: CarQuery) -> bool:
    return (q.effective_topic == "fair" or q.kind == "compare") and q.state != "sold"


def usable(row: Row | None) -> bool:
    return row is not None and price(row) is not None
