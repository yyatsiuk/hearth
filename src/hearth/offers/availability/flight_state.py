"""KAYAK's completed public poll supplies dated segments and the fare behind each price link."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from itertools import islice
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hearth.offers.availability.compare import fare_key
from hearth.offers.availability.dom import painted_card, shown_branches, text_content, walk
from hearth.offers.availability.offers import Offer, OfferLink, at

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


class Leg(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=200)
    day: date
    origin: str
    dest: str
    times: str
    duration: str
    stops: int = Field(ge=0, le=9)
    via: str
    carrier: str

    @property
    def stop_label(self) -> str:
        return (
            "nonstop" if not self.stops else f"{self.stops} stop" + ("s" if self.stops > 1 else "")
        )


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=200)
    legs: tuple[Leg, ...]
    rank: int = Field(ge=1, le=10000)
    details_id: str
    details_url: str = Field(default="", max_length=2000)
    brand: str
    bags: str
    price: Decimal = Field(gt=0, le=1_000_000)


_QUOTES = TypeAdapter(tuple[Quote, ...])
_MONEY = re.compile(r"\$([\d,]+(?:\.\d{2})?)")


def _length(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02}m"


def _leg(data: object, ref: object, node: Node) -> Leg | None:
    leg = at(data, "legs", str(at(ref, "id")))
    parts = at(leg, "segments")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 10:
        return None
    segments = [at(data, "segments", str(at(s, "id"))) for s in parts]
    start = at(segments[0], "origin")
    dest = at(segments[-1], "destination")
    minutes = at(leg, "duration")
    if not (
        isinstance(start, str)
        and re.fullmatch(r"[A-Z]{3}", start)
        and isinstance(dest, str)
        and re.fullmatch(r"[A-Z]{3}", dest)
        and isinstance(minutes, int)
        and 0 < minutes < 10000
    ):
        return None
    try:
        depart = datetime.fromisoformat(str(at(segments[0], "departure")))
        arrive = datetime.fromisoformat(str(at(segments[-1], "arrival")))
    except ValueError:
        return None
    offset = (arrive.date() - depart.date()).days
    times = (
        depart.strftime("%I:%M %p").lower().lstrip("0")
        + " \u2013 "
        + arrive.strftime("%I:%M %p").lower().lstrip("0")
        + (f"{offset:+}" if offset else "")
    )
    words = [x.text.strip() for x in walk(node) if x.tag == "#text" and x.text.strip()]
    stops = len(segments) - 1
    stop = "nonstop" if not stops else f"{stops} stop" + ("s" if stops > 1 else "")
    visible = text_content(node).replace("\xa0", " ")
    i = words.index(stop) if stop in words else 0
    if (
        i < 1
        or len(words[i - 1]) > 100
        or _length(minutes) not in visible
        or start + "-" + dest not in visible
        or times not in visible
    ):
        return None
    via = []
    for j, seg in enumerate(segments[:-1]):
        airport = at(seg, "destination")
        if (
            not isinstance(airport, str)
            or not re.fullmatch("[A-Z]{3}", airport)
            or airport != at(segments[j + 1], "origin")
        ):
            return None
        wait = at(parts[j], "layover", "duration")
        via.append(
            airport + (" " + _length(wait) if isinstance(wait, int) and 0 <= wait < 10000 else "")
        )
    return Leg(
        day=depart.date(),
        origin=start,
        dest=dest,
        times=times,
        duration=_length(minutes),
        stops=stops,
        via=", ".join(via),
        carrier=words[i - 1],
    )


def _price_link(url: str) -> tuple[str, str] | None:
    try:
        u = urlsplit(url)
    except ValueError:
        return None
    if (u.scheme or u.netloc) and (u.scheme, u.netloc) != ("https", "www.kayak.com"):
        return None
    if u.path == "/book/flight":
        code = parse_qs(u.query).get("code", [])
        return ("book", code[0]) if len(code) == 1 and len(code[0]) <= 512 else None
    if m := re.fullmatch(r"/flights/[^?#]+/details/([A-Za-z0-9_-]{1,128})", u.path):
        return ("details", m[1])
    return None


def _options(data: object) -> dict[tuple[str, str, Decimal], tuple[object, object]]:
    results = at(data, "results")
    if not isinstance(results, list):
        return {}
    offers: dict[tuple[str, str, Decimal], tuple[object, object]] = {}
    for row in islice(results, 120):
        if at(row, "type") != "core":
            continue
        opts = at(row, "bookingOptions")
        featured = at(row, "featuredBookingOptions")
        if not isinstance(opts, list) or not isinstance(featured, list) or not featured:
            continue
        winning = at(featured[0], "winningBookingOptionIndex")
        for i, b in enumerate(opts[:160]):
            price = at(b, "displayPrice", "price")
            if (
                not isinstance(price, (int, float))
                or not 0 < price <= 1_000_000
                or at(b, "displayPrice", "currency") != "USD"
            ):
                continue
            value = Decimal(str(price))
            if i == winning and isinstance(row, dict) and isinstance(row.get("shareableId"), str):
                offers["details", row["shareableId"], value] = row, b
            if link := _price_link(str(at(b, "bookingUrl", "url"))):
                offers[link[0], link[1], value] = row, b
    return offers


def _quote(
    node: Node,
    data: object,
    offers: dict[tuple[str, str, Decimal], tuple[object, object]],
    path: str,
    rank: int,
) -> Quote | None:
    nodes = tuple(walk(node))
    price_links = [
        (n, m[1]) for n in nodes if n.tag == "a" and (m := _MONEY.fullmatch(text_content(n)))
    ]
    if len(price_links) != 1:
        return None
    anchor, amount = price_links[0]
    price = Decimal(amount.replace(",", ""))
    href = anchor.attrs.get("href", "")
    link = _price_link(href)
    if not link or not (match := offers.get((link[0], link[1], price))):
        return None
    if link[0] == "details" and urlsplit(href).path != path + "/details/" + link[1]:
        return None
    row, booking = match
    refs = at(row, "legs")
    visible = [n for n in nodes if n.tag == "li"]
    if not isinstance(refs, list) or not 1 <= len(refs) <= 2 or len(refs) != len(visible):
        return None
    legs = [_leg(data, ref, n) for ref, n in zip(refs, visible, strict=True)]
    if any(leg is None for leg in legs):
        return None
    brand = ""
    # The source puts the fare brand between its price and its Select button.
    tail = [
        n.text.strip()
        for n in nodes[nodes.index(anchor) + 1 :]
        if n.tag == "#text" and n.text.strip()
    ]
    if len(tail) >= 3 and tail[2] == "Select" and len(tail[1]) <= 65:
        brand = tail[1]
    names = at(booking, "localizedFareDisplayNames")
    if (
        not brand
        and isinstance(names, list)
        and len(names) == 1
        and isinstance(names[0], str)
        and len(names[0]) <= 65
        and names[0].isprintable()
    ):
        brand = names[0]
    bags = []
    for k, kind in (("carryOnDisplay", "carry-on"), ("checkedBagDisplay", "checked bag")):
        how = at(booking, "fees", k)
        if how == "Included":
            bags.append(kind + " incl.")
        elif how == "Not included":
            bags.append(kind + " extra")
    return Quote(
        legs=tuple(leg for leg in legs if leg),
        rank=rank,
        details_id=link[1] if link[0] == "details" else "",
        details_url=(
            urljoin("https://www.kayak.com", href)
            if link[0] == "details"
            and len(href) < 1900
            and not (
                set(parse_qs(urlsplit(href).query, keep_blank_values=True))
                - {"viewId", "searchId", "sortMode", "viewRank"}
            )
            else ""
        ),
        brand=brand,
        bags=", ".join(bags),
        price=price,
    )


def completed_search(response: object, url: str) -> bool:
    if at(response, "status") != "complete" or at(response, "priceMode") != "per-person":
        return False
    party = at(response, "searchStatus", "passengerDetails")
    if not isinstance(party, list) or len(party) != 1 or at(party[0], "type") != "ADT":
        return False
    path = urlsplit(url).path
    try:
        search = urlsplit(str(at(response, "searchUrl", "url")))
    except ValueError:
        return False
    # KAYAK drops "-3days" from the completed poll's flexible-week address.
    paths = {path, path.removesuffix("-3days")} if path.endswith("-flexible-3days") else {path}
    return search.path in paths and (
        not (search.scheme or search.netloc)
        or (search.scheme, search.netloc) == ("https", "www.kayak.com")
    )


def flight_state(root: Node, response: object, url: str, *, painted_only: bool = False) -> str:
    if not completed_search(response, url):
        return ""
    path = urlsplit(url).path
    offers = _options(response)
    rows = []
    for node in shown_branches(root) if painted_only else walk(root):
        m = re.fullmatch(r"Result item ([1-9]\d{0,3})", node.attrs.get("aria-label", ""))
        if not m:
            continue
        card = painted_card(node) if painted_only else node
        if card is not None and (row := _quote(card, response, offers, path, int(m[1]))):
            rows.append(row)
            if len(rows) == 100:
                break
    return _QUOTES.dump_json(tuple(rows)).decode() if rows else ""


def structured_fares(
    state: str,
    route: list[tuple[tuple[str, ...], tuple[str, ...], date]],
    max_stops: int | None,
    *,
    show_airports: bool,
) -> list[tuple[int, str, Offer]]:
    try:
        quotes = _QUOTES.validate_json(state)
    except ValidationError:
        return []
    rows = []
    for q in quotes:
        if (
            len(q.legs) != len(route)
            or any(
                leg.origin not in o or leg.dest not in d or leg.day != day
                for leg, (o, d, day) in zip(q.legs, route, strict=True)
            )
            or any(max_stops is not None and leg.stops > max_stops for leg in q.legs)
        ):
            continue
        parts = [
            (f"{leg.origin}→{leg.dest} " if show_airports else "")
            + f"{leg.times} {leg.duration} {leg.stop_label}"
            + (" via " + leg.via if leg.via else "")
            + " "
            + leg.carrier
            for leg in q.legs
        ]
        first = q.legs[0]
        key = fare_key(
            first.origin, first.dest, first.times, first.carrier, first.stop_label, str(q.price)
        )
        rows.append(
            (
                q.rank,
                q.details_id,
                Offer(
                    q.price,
                    " · ".join(filter(None, [" / ".join(parts), q.brand, q.bags])),
                    key=key,
                    carrier=first.carrier,
                    link=OfferLink("Offer page", q.details_url) if q.details_url else None,
                ),
            )
        )
    return list(dict.fromkeys(rows))
