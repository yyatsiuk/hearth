"""Airbnb ListItem microdata and the rendered price inside that same listing card."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from hearth.models import Document
from hearth.offers.availability.diagnosis import place_mismatch, select
from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.offers import Offer, average, stated_taxes
from hearth.offers.availability.places import place_parts, same_locality
from hearth.offers.availability.query import Lookup, same_search

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


class Rental(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=300)
    name: str
    kind_place: str
    url: str
    total: Decimal
    nights: int
    rating: str
    cancellation: bool
    tax: str
    layout: str = ""
    fee_items: str = ""


_RENTALS = TypeAdapter(tuple[Rental, ...])
_PRICE = r"\$((?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?)"
_RATING = re.compile(r"(\d(?:\.\d{1,2})?) out of 5 average rating,\s*([\d,]+) reviews?")


def _dated_link(url: str, nodes: tuple[Node, ...]) -> str | None:
    absolute = urljoin("https://www.airbnb.com", url)
    link = urlsplit(absolute)
    if (link.scheme, link.netloc) != ("https", "www.airbnb.com") or not re.fullmatch(
        r"/rooms/\d+", link.path
    ):
        return None
    q = parse_qs(link.query, keep_blank_values=True)
    if any(len(q.get(k, [])) != 1 for k in ("adults", "check_in", "check_out")):
        return None
    for node in nodes:
        if node.tag != "a" or not (href := node.attrs.get("href")):
            continue
        anchor = urljoin(absolute, href)
        guests = parse_qs(urlsplit(anchor).query, keep_blank_values=True)
        if same_search(anchor, absolute) and all(
            guests.get(k, ["0"]) == ["0"] for k in ("children", "infants", "pets")
        ):
            return (
                link.path
                + "?"
                + urlencode({k: q[k][0] for k in ("adults", "check_in", "check_out")})
            )
    return None


def _fee_items(price: str) -> str:
    # Only report line items attached to this listing's displayed stay total.
    terms = [
        line.strip()
        for line in price.splitlines()
        if re.fullmatch(
            rf"(?:cleaning|(?:Airbnb )?service) fee(?:[: ]+{_PRICE}| (?:included|excluded))",
            line.strip(),
            re.I,
        )
    ]
    if not terms:
        return ""
    for name in ("cleaning", "service"):
        if not any(name in term.casefold() for term in terms):
            terms.append(f"{name} fee not itemized")
    return " · ".join(dict.fromkeys(terms))


def _rent(node: Node) -> Rental | None:
    nodes = tuple(walk(node))
    meta = {n.attrs.get("itemprop"): n.attrs.get("content", "") for n in nodes if n.tag == "meta"}
    try:
        dated = _dated_link(meta.get("url", ""), nodes)
    except ValueError:
        return None
    # A nested recommendation cannot provide the missing price of this listing.
    if not dated or any(n.attrs.get("itemtype", "").endswith("/ListItem") for n in nodes[1:]):
        return None
    data = {
        n.attrs["data-testid"]: (
            "\n".join(x.text.strip() for x in walk(n) if x.text.strip())
            if n.attrs["data-testid"] == "price-availability-row"
            else text_content(n)
        )
        for n in nodes
        if n.attrs.get("data-testid")
        in {"listing-card-title", "listing-card-name", "price-availability-row"}
    }
    name = meta.get("name", "")
    if name != data.get("listing-card-name") or not name or not data.get("listing-card-title"):
        return None
    price = data.get("price-availability-row", "").replace("\xa0", " ")
    nights = set(re.findall(r"for (\d+) nights?\b", price))
    amounts = set(
        re.findall(r"^" + _PRICE + r" (?:for \d+ nights?\b|total before taxes\b)", price, re.M)
    )
    if len(nights) != 1 or len(amounts) != 1:
        return None
    rating = _RATING.search(text_content(node))
    layout = dict.fromkeys(
        el.text.strip()
        for sub in nodes
        if sub.attrs.get("data-testid") == "listing-card-subtitle"
        for el in walk(sub)
        if re.fullmatch(
            r"\d+(?:\.5)? (?:bedrooms?|(?:(?:queen|king|single|double) )?beds?|baths?|guests?)",
            el.text.strip(),
        )
    )
    stated = stated_taxes(price.splitlines())
    try:
        return Rental(
            name=name,
            kind_place=data["listing-card-title"],
            url=dated,
            total=Decimal(amounts.pop().replace(",", "")),
            nights=int(nights.pop()),
            rating=f"{rating[1]}/5 ({rating[2]})" if rating else "",
            cancellation="Free cancellation" in price,
            tax=(
                "before taxes"
                if "total before taxes" in price
                else "taxes not stated"
                if stated == "taxes/fees not stated"
                else stated
            ),
            layout=", ".join(layout),
            fee_items=_fee_items(price),
        )
    except (ValidationError, ValueError):
        return None


def rental_state(root: Node) -> str:
    rows = []
    for node in walk(root):
        if node.attrs.get("itemtype") not in (
            "http://schema.org/ListItem",
            "https://schema.org/ListItem",
        ):
            continue
        if row := _rent(node):
            rows.append(row)
            if len(rows) == 100:
                break
    return _RENTALS.dump_json(tuple(rows)).decode()


def rental_place(trip: Lookup, title: str, card_place: str | None = None) -> bool:
    requested = trip.stay_place
    active = place_parts(title)
    if requested.landmark or not same_locality(requested, active):
        return False
    if card_place is None:
        return True
    card = place_parts(card_place)
    return (
        same_locality(requested, card)
        and (not requested.country or requested.country in (active.country, card.country))
        and (not requested.state or requested.state in (active.state, card.state))
    )


def rentals(trip: Lookup, doc: Document) -> tuple[list[Offer], str]:
    title = re.match(r"Airbnb \| (.+?) - (.+)", doc.title or "", re.I)
    if not trip.end or not title:
        return [], place_mismatch(trip)
    # The public title often puts the state/country after the rental description.
    place = title[1]
    if " - " in title[2]:
        displayed = place_parts(place)
        qualified = f"{displayed.city}, {title[2].rsplit(' - ', 1)[1]}"
        region = place_parts(qualified)
        if region.country:
            if not same_locality(displayed, region):
                return [], place_mismatch(trip)
            if not displayed.state:
                place = qualified
    if not rental_place(trip, place):
        return [], place_mismatch(trip)
    try:
        cards = _RENTALS.validate_json(doc.meta.get("travel_rentals", "[]"))
    except ValidationError:
        return [], "The source supplied no verifiable dated vacation home offers."
    nights = (trip.end - trip.start).days
    found: list[Offer | str] = []
    all_fees = "Prices include all fees" in doc.markdown.splitlines()
    for card in cards:
        link = urlsplit(card.url)
        if (
            card.nights != nights
            or re.search(
                r"\b(?:room|hotel|hostel|shared|bed and breakfast)\b",
                card.kind_place.split(" in ")[0],
                re.I,
            )
            or parse_qs(link.query)
            != {
                "adults": [str(trip.adults)],
                "check_in": [str(trip.start)],
                "check_out": [str(trip.end)],
            }
        ):
            continue
        _, separator, city = card.kind_place.rpartition(" in ")
        if not separator or not rental_place(trip, place, city):
            found.append("destination")
            continue
        if trip.max_price and card.total > trip.max_price * nights:
            found.append("max_price")
            continue
        details = [
            card.name,
            card.kind_place.rsplit(" in ", 1)[0],
            str(average(card.total, nights)) + "/night",
            card.layout,
            card.rating,
            "free cancellation" if card.cancellation else "",
            "https://www.airbnb.com" + card.url,
        ]
        tax = card.tax
        if not all_fees and "fees" not in tax:
            tax += " · fee inclusion not stated"
        fees = card.fee_items or "cleaning and service fees not itemized"
        found.append(Offer(card.total, " · ".join(filter(None, details)), f"{tax} · {fees}"))
    return select(
        trip, found, missing="The source supplied no verifiable dated vacation home offers."
    )
