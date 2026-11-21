"""Booking's result cards bind the current offer to a property, dates and room occupancy."""

import re
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import parse_qs, unquote_plus, urlsplit

from hearth.availability.query import Lookup
from hearth.models import Document

_HEADER = re.compile(
    r"^### \[([^\n]{1,200}?) Opens in new window\]\((https://www\.booking\.com/hotel/[^\n]+)\)$",
    re.M,
)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?"
_CURRENT = re.compile(
    rf"^(?:Price |Original price \${_AMOUNT}\. Current price )\$({_AMOUNT})\.?$", re.M
)


def _room_link(url: str, trip: Lookup) -> bool:
    # Dated links beside each result distinguish requested rates from nearby-date suggestions.
    q = parse_qs(urlsplit(url).query)
    return all(
        q.get(k) == [v]
        for k, v in {
            "checkin": str(trip.start),
            "checkout": str(trip.end),
            "group_adults": str(trip.adults),
            "group_children": "0",
            "no_rooms": "1",
        }.items()
    )


def _rate(card: str, occupancy: str, nights: int, trip: Lookup) -> str | None:
    head = _HEADER.match(card)
    if not head or not _room_link(head[2], trip):
        return None
    # End the offer at its availability link; never borrow a price from a recommendation.
    body, marker, button = card.partition("\n[See availability](")
    if not marker or "members-only" in body.lower() or "sign in for" in body.lower():
        return None
    target = button.partition("\n")[0].removesuffix(")")
    if not target.startswith("https://www.booking.com/hotel/") or (
        urlsplit(target).path != urlsplit(head[2]).path or not _room_link(target, trip)
    ):
        return None
    before, sep, after = body.partition(f"\n{occupancy}\n")
    room = re.findall(r"^#### ([^\n]{1,160})$", before, re.M)
    amounts = _CURRENT.findall(after)
    if not sep or len(room) != 1 or len(amounts) != 1:
        return None
    total = Decimal(amounts[0].replace(",", ""))
    average = (total / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    tax = (
        "includes taxes and fees"
        if "Includes taxes and fees" in after.splitlines()
        else "taxes/fees unspecified"
    )
    name = head[1].removesuffix(" Ad")
    placement = " (sponsored)" if name != head[1] else ""
    return (
        f"{name}{placement} · {room[0]} · USD {total:,} for the stay · "
        f"USD {average:,} average/night (calculated) · {tax}"
    )


def stays(trip: Lookup, doc: Document) -> list[str]:
    city = unquote_plus(doc.title or "").casefold()
    if not trip.end or f"search results: {trip.destination.casefold()}." not in city:
        return []
    if not re.search(r"(?im)^## Property Type\n\n\[x\]\n\nHotels$", doc.markdown):
        return []
    nights = (trip.end - trip.start).days
    duration = f"{nights} night{'s' if nights != 1 else ''}"
    occupancy = f"{duration}, {trip.adults} adult{'s' if trip.adults != 1 else ''}"
    found = []
    for card in re.split(r"(?m)^(?=### )", doc.markdown):
        if line := _rate(card, occupancy, nights, trip):
            found.append(line)
    return list(dict.fromkeys(found))
