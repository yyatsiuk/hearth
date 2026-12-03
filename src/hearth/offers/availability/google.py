"""Read Google Flights' visible itinerary cards and their public Select flight labels."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.offers.availability.airports import airports
from hearth.offers.availability.compare import fare_key
from hearth.offers.availability.dom import walk
from hearth.offers.availability.offers import Offer, OfferLink

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node
    from hearth.models import Document
    from hearth.offers.availability.query import Lookup

_TIME = r"(?:1[0-2]|[1-9]):[0-5]\d [AP]M"
_DAY = r"[A-Za-z]+, [A-Za-z]+ \d{1,2}"
_USD = r"(?:[1-9]\d{0,6}|[1-9]\d{0,2}(?:,\d{3}){1,2})(?:\.\d{2})?"
_LABEL = re.compile(
    rf"From (?P<amount>{_USD}) US dollars?"
    r"(?P<rt> round trip total)?\. "
    r"(?P<stops>Nonstop|[1-9] stops?) flight with (?P<carrier>.{1,100}?)\. "
    rf"Leaves .{{1,200}}? at (?P<depart>{_TIME}) on (?P<day>{_DAY}) "
    rf"and arrives at .{{1,200}}? at (?P<arrive>{_TIME}) on (?P<arrival>{_DAY})\. "
    r"Total duration (?P<duration>\d+ (?:hr(?: \d+ min)?|min))\."
)
_TRACK = re.compile(
    r"Track prices from .+ departing (\d{4}-\d\d-\d\d)(?: and returning (\d{4}-\d\d-\d\d))?"
)


class Card(BaseModel):
    model_config = ConfigDict(frozen=True)
    origin: str
    dest: str
    times: str
    carrier: str
    duration: str
    stops: str = Field(pattern=r"^(?:nonstop|[1-9] stops?)$")
    price: Decimal = Field(gt=0)


class Search(BaseModel):
    model_config = ConfigDict(frozen=True)
    start: date
    end: date | None
    cards: tuple[Card, ...]


def visible(n: Node) -> bool:
    return bool(
        n.rect
        and n.rect.width > 0
        and n.rect.height > 0
        and n.styles.get("visibility") not in {"hidden", "collapse"}
        and n.styles.get("opacity") != "0"
        and n.attrs.get("aria-hidden") != "true"
    )


def _day(d: date) -> str:
    return f"{d:%A, %B} {d.day}"


def _card(node: Node, start: date, *, returning: bool) -> Card | None:
    nodes = [n for n in walk(node) if visible(n)]
    labels = [n.attrs.get("aria-label", "") for n in nodes if n.attrs.get("role") == "link"]
    if len(labels) != 1 or not labels[0].endswith("Select flight"):
        return None
    m = _LABEL.match(labels[0])
    words = [n.text.strip() for n in nodes if n.tag == "#text" and n.text.strip()]
    prices = {Decimal(w[1:].replace(",", "")) for w in words if re.fullmatch(r"\$" + _USD, w)}
    routes = [
        (o, d)
        for o, sep, d in zip(words, words[1:], words[2:], strict=False)
        if sep == "\u2013" and re.fullmatch("[A-Z]{3}", o) and re.fullmatch("[A-Z]{3}", d)
    ]
    if (
        not m
        or len(routes) != 1
        or bool(m["rt"]) != returning
        or m["day"] != _day(start)
        or prices != {Decimal(m["amount"].replace(",", ""))}
    ):
        return None
    if start.year in (1, 9999):
        return None
    # Overnight flights can cross the date line in either direction.
    offsets = [i for i in range(-1, 4) if _day(start + timedelta(days=i)) == m["arrival"]]
    if len(offsets) != 1:
        return None
    times = f"{m['depart']} \u2013 {m['arrive']}" + (f"{offsets[0]:+}" if offsets[0] else "")
    return Card(
        origin=routes[0][0],
        dest=routes[0][1],
        times=times,
        carrier=m["carrier"],
        duration=m["duration"],
        stops=m["stops"].lower(),
        price=Decimal(m["amount"].replace(",", "")),
    )


def google_state(root: Node, md: str) -> str:
    if (
        not re.search(r"(?m)^[1-9]\d* results? returned\.$", md)
        or "Prices include required taxes + fees for 1 adult." not in md
    ):
        return ""
    nodes = tuple(walk(root))
    if any(visible(n) and n.attrs.get("role") == "progressbar" for n in nodes):
        return ""
    dates = {
        m.groups()
        for n in nodes
        if visible(n)
        and n.attrs.get("role") == "switch"
        and (m := _TRACK.fullmatch(n.attrs.get("aria-label", "")))
    }
    if len(dates) != 1:
        return ""
    departure, back = dates.pop()
    try:
        start = date.fromisoformat(departure)
        end = date.fromisoformat(back) if back else None
    except ValueError:
        return ""
    cards = tuple(
        c
        for n in nodes
        if n.tag == "li" and visible(n) and (c := _card(n, start, returning=end is not None))
    )
    return Search(start=start, end=end, cards=cards[:100]).model_dump_json() if cards else ""


def google_offers(
    trip: Lookup,
    doc: Document,
    groups: tuple[tuple[str, ...], tuple[str, ...]] | None = None,
) -> list[Offer]:
    try:
        page = Search.model_validate_json(doc.meta.get("travel_google", ""))
    except ValidationError:
        return []
    # Google's outbound selection screen cannot prove stops or times on the return leg.
    if (page.start, page.end) != (trip.start, trip.end) or (
        trip.end and trip.max_stops is not None
    ):
        return []
    origin, destination = groups or (airports(str(trip.origin)), airports(trip.destination))
    rows = []
    for c in page.cards:
        stops = 0 if c.stops == "nonstop" else int(c.stops.split()[0])
        if (
            c.origin not in origin
            or c.dest not in destination
            or (trip.max_stops is not None and stops > trip.max_stops)
            or (trip.max_price is not None and c.price > trip.max_price)
        ):
            continue
        key = fare_key(c.origin, c.dest, c.times, c.carrier, c.stops, str(c.price))
        rows.append(
            Offer(
                c.price,
                f"{c.origin}→{c.dest} {c.times} {c.duration} {c.stops} {c.carrier}",
                key=key,
                carrier=c.carrier,
                link=OfferLink("Search page", trip.comparison_url),
            )
        )
    return list(dict.fromkeys(rows))
