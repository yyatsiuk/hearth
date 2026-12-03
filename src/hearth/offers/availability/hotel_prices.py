"""Public room rates confirmed against the reservation page selected by the property."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hearth.offers.availability.dom import walk
from hearth.offers.availability.google import visible
from hearth.offers.availability.hotel_site import named, public_link
from hearth.offers.availability.offers import Offer, OfferLink, stated_taxes
from hearth.offers.availability.query import same_search

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node
    from hearth.models import Document
    from hearth.offers.availability.query import Lookup

_MONEY = r"(?:[1-9]\d{0,5}|[1-9]\d{0,2},\d{3})(?:\.\d{2})?"
_RESTRICTED = re.compile(
    r"\b(?:members?(?:ship)?|rewards?|loyalty|corporate|group rate|residents?|government|"
    r"military|AAA|AARP|promo code|packages? for|minimum stay)\b",
    re.I,
)


class RoomRate(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=180)
    room: str
    plan: str
    tax: str
    price: Decimal = Field(gt=0, le=1_000_000)


_RATES = TypeAdapter(tuple[RoomRate, ...])

_SYNXIS_PARAMS = {
    "hotel",
    "chain",
    "config",
    "theme",
    "level",
    "locale",
    "currency",
    "productcurrency",
    "arrive",
    "depart",
    "adult",
    "child",
    "rooms",
}


def site_minder_state(root: Node, trip: Lookup) -> str:
    if not trip.end:
        return ""
    nodes = tuple(walk(root))
    texts = {" ".join(n.text.split()).casefold() for n in nodes if n.tag == "#text" and visible(n)}
    dates = " \u2013 ".join(f"{d:%a}, {d.day} {d:%b %y}" for d in (trip.start, trip.end))
    guests = f"{trip.adults} guest" + ("s" if trip.adults != 1 else "")
    if dates.casefold() not in texts or f"1 room, {guests}" not in texts:
        return ""
    nights = (trip.end - trip.start).days
    basis = f"{nights} night" + ("s" if nights != 1 else "") + f", {guests}"
    cards = []
    for card in nodes:
        if "book-price" not in card.attrs.get("class", "").split() or not visible(card):
            continue
        buttons = [
            c
            for c in walk(card)
            if c.tag == "button"
            and visible(c)
            and "disabled" not in c.attrs
            and c.attrs.get("aria-disabled") != "true"
            and c.attrs.get("aria-label", "").startswith("Select, ")
        ]
        if len(buttons) != 1:
            continue
        label = " ".join(buttons[0].attrs["aria-label"].split())
        m = re.fullmatch(
            r"Select, (.{1,140}?) - (.{1,140}?), (.{1,160}), USD ("
            + _MONEY
            + ") for "
            + re.escape(basis),
            label,
        )
        words = {" ".join(c.text.split()) for c in walk(card) if c.tag == "#text" and visible(c)}
        if (
            not m
            or _RESTRICTED.search(label)
            or f"USD {m[4]}" not in words
            or f"Cost for {basis}" not in words
        ):
            continue
        cards.append(
            RoomRate(
                room=m[1], plan=m[2], tax=stated_taxes(words), price=Decimal(m[4].replace(",", ""))
            )
        )
    return _RATES.dump_json(tuple(cards[:250])).decode() if cards else ""


def _synxis_rate(block: str, expected: str, room: str) -> Offer | None:
    heading, _, body = block.partition("\n")
    m = re.fullmatch(r"### \[([^\[\]\n]{1,120})\]\((https://[^)\s]+)\)", heading)
    if not m or not public_link(m[2]) or not same_search(m[2], expected):
        return None
    args = parse_qs(urlsplit(m[2]).query, keep_blank_values=True)
    if args.get("productcurrency") != ["USD"] or set(args) - _SYNXIS_PARAMS:
        return None
    plain = re.sub(r"\]\(https?://[^)\n]*\)", "]", body)
    lines = [s.strip() for s in plain.splitlines() if s.strip()]
    if lines.count("Per Night") != 1 or _RESTRICTED.search(m[1] + " " + plain):
        return None
    price_lines = lines[: lines.index("Per Night")]
    # Some engines insert a financing link between the nightly amount and its unit.
    if price_lines and re.fullmatch(r"or from \[\$[\d,.]+/moper month\]", price_lines[-1]):
        price_lines.pop()
    if not price_lines or not re.fullmatch(r"\$" + _MONEY, price_lines[-1]):
        return None
    amount = Decimal(price_lines[-1][1:].replace(",", ""))
    tax = stated_taxes(lines)
    if "Including all fees - Excluding Taxes" in lines:
        tax = "all fees included, taxes excluded"
    return Offer(amount, f"{room} · {m[1]}", tax, link=OfferLink("Property page", m[2]))


def direct_rates(trip: Lookup, doc: Document, expected: str) -> tuple[list[Offer], str]:
    if any(
        (trip.max_price, trip.min_rating, trip.distance_m, trip.free_cancellation, trip.breakfast)
    ):
        return [], ""
    title = doc.title or ""
    final_params = parse_qs(urlsplit(doc.final_url).query, keep_blank_values=True)
    if urlsplit(expected).netloc == "direct-book.com":
        if (
            set(final_params) - set(parse_qs(urlsplit(expected).query)) - {"locale", "trackPage"}
            or not title.endswith(" - Availability")
            or not named(title.removesuffix(" - Availability"), trip)
        ):
            return [], ""
        try:
            cards = _RATES.validate_json(doc.meta.get("travel_direct_rooms", ""))
        except ValidationError:
            return [], ""
        rows = [
            Offer(c.price, f"{c.room} · {c.plan}", c.tax, link=OfferLink("Property page", expected))
            for c in cards
        ]
        return list(dict.fromkeys(rows)), "USD stay total"
    label = " - Reservations - Room Availability"
    if (
        set(final_params) - _SYNXIS_PARAMS
        or final_params.get("productcurrency", ["USD"]) != ["USD"]
        or not title.endswith(label)
        or not named(title.removesuffix(label).split(" - ")[0], trip)
    ):
        return [], ""
    rows = []
    for block in re.split(r"(?m)^(?=## )", doc.markdown):
        room, _, body = block.partition("\n")
        if not room.startswith("## ") or len(room) > 150 or "[Room Details](" not in body:
            continue
        for rate in re.split(r"(?m)^(?=### )", body):
            if row := _synxis_rate(rate, expected, room[3:]):
                rows.append(row)
    return list(dict.fromkeys(rows)), "USD per night"
