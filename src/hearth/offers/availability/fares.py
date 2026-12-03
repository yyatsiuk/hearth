"""A dated KAYAK details link prices exactly the legs immediately preceding it."""

import re
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from hearth.models import Document
from hearth.offers.availability.airports import selected_airports
from hearth.offers.availability.compare import fare_key
from hearth.offers.availability.flight_state import structured_fares
from hearth.offers.availability.offers import Offer, OfferLink
from hearth.offers.availability.query import Lookup

_TIME = r"(?:1[0-2]|[1-9]):[0-5]\d [ap]m"
_LEG = re.compile(
    rf"(?P<number>[12])\. (?:\[ \]\n\n   )?(?P<times>{_TIME}(?:\+\d)? \u2013 {_TIME}(?:\+\d)?)\n\n"
    r"   (?P<carrier>[^\n]{1,100})\n\n   (?P<stops>nonstop|[1-9] stops?)\n\n"
    r"(?:   (?P<via>[^\n]{1,400})\n\n)?   (?P<duration>\d{1,3}h \d{2}m)\n\n"
    r"   (?P<origin>[A-Z]{3})\n\n   \\\-\n\n   (?P<destination>[A-Z]{3})\n"
)
_VIA = re.compile(r"(?:^|,\s*)([A-Z]{3})(?: (\d{1,3}h \d{2}m) layover)?(?=,|$)")
_AMOUNT = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?"
_PRICE = re.compile(
    rf"\s*(?:\${_AMOUNT} / person directly with [^\n]+\n\n)?"
    rf"\[\$({_AMOUNT})\]\((https://www\.kayak\.com/flights/[^\s)]+)\)\n"
)


def _short(day: date) -> str:
    return f"{day.month}/{day.day}"


def fares(trip: Lookup, doc: Document) -> list[Offer]:
    origin, dest = str(trip.origin).upper(), trip.destination.upper()
    from_airports = selected_airports(origin, doc.meta)
    to_airports = selected_airports(dest, doc.meta)
    metro = from_airports != (origin,) or to_airports != (dest,)
    itinerary = [(from_airports, to_airports, trip.start)]
    if trip.end:
        itinerary.append((to_airports, from_airports, trip.end))
    ranked = structured_fares(
        doc.meta.get("travel_flights", ""), itinerary, trip.max_stops, show_airports=metro
    )
    known = {(identifier, row.price) for _, identifier, row in ranked if identifier}
    dates = _short(trip.start) + (f" \u2013 {_short(trip.end)}" if trip.end else "")
    if (
        doc.meta.get("travel_poll_only") != "true"
        and doc.title == f"{origin} to {dest}, {dates}"
        and "Prices are per person" in doc.markdown
    ):
        routes = [(o, d) for o, d, _ in itinerary]
        for rank, identifier, row in _dated_cards(trip, doc, routes, show_airports=metro):
            if (identifier, row.price) not in known:
                ranked.append((rank, identifier, row))
    return list(dict.fromkeys(row for _, _, row in sorted(ranked, key=lambda item: item[0])))


def _dated_cards(
    trip: Lookup,
    doc: Document,
    routes: list[tuple[tuple[str, ...], tuple[str, ...]]],
    *,
    show_airports: bool,
) -> list[tuple[int, str, Offer]]:
    path = urlsplit(trip.url).path
    found = []
    for index_in_page, block in enumerate(re.split(r"(?m)^(?=1\. )", doc.markdown)):
        rest = block
        legs: list[re.Match[str]] = []
        for index, route in enumerate(routes, 1):
            leg = _LEG.match(rest)
            if (
                not leg
                or leg["number"] != str(index)
                or leg["origin"] not in route[0]
                or leg["destination"] not in route[1]
            ):
                break
            if (
                trip.max_stops is not None
                and (0 if leg["stops"] == "nonstop" else int(leg["stops"][0])) > trip.max_stops
            ):
                break
            legs.append(leg)
            rest = rest[leg.end() :]
        else:
            if row := _offer(
                legs,
                rest,
                path,
                doc,
                index_in_page,
                show_airports=show_airports,
            ):
                found.append(row)
    return found


def _offer(
    legs: list[re.Match[str]],
    rest: str,
    path: str,
    doc: Document,
    index_in_page: int,
    *,
    show_airports: bool,
) -> tuple[int, str, Offer] | None:
    price = _PRICE.match(rest)
    if not price:
        return None
    link = urlsplit(price[2])
    # This exact path encodes the airports, dates and KAYAK's single-adult default.
    # Opaque booking redirects and multi-adult path variants cannot prove the trip.
    if not re.fullmatch(re.escape(path) + r"/details/[A-Za-z0-9_-]+", link.path):
        return None
    if set(parse_qs(link.query, keep_blank_values=True)) - {
        "viewId",
        "searchId",
        "sortMode",
        "viewRank",
    }:
        return None
    value = Decimal(price[1].replace(",", ""))
    brand = re.match(r"\s*([^\n\[\]]{1,65})\n\n\[Select\]", rest[price.end() :])
    parts = []
    for leg in legs:
        via = _VIA.findall(leg["via"] or "")
        count = 0 if leg["stops"] == "nonstop" else int(leg["stops"][0])
        if len(via) != count:
            return None
        stops = leg["stops"] + (
            " via " + ", ".join(" ".join(filter(None, x)) for x in via) if via else ""
        )
        route = f"{leg['origin']}→{leg['destination']} " if show_airports else ""
        parts.append(f"{route}{leg['times']} {leg['duration']} {stops} {leg['carrier']}")
    first = legs[0]
    key = fare_key(
        first["origin"],
        first["destination"],
        first["times"],
        first["carrier"],
        first["stops"],
        price[1],
    )
    bags = doc.meta.get("fare_bags_" + link.path.rsplit("/", 1)[-1], "")
    view_rank = parse_qs(link.query).get("viewRank", [""])[0]
    rank = int(view_rank) if re.fullmatch(r"[1-9]\d{0,3}", view_rank) else index_in_page
    return (
        rank,
        link.path.rsplit("/", 1)[-1],
        Offer(
            value,
            " / ".join(parts)
            + (" · " + brand[1] if brand else "")
            + (" · " + bags if bags else ""),
            key=key,
            carrier=first["carrier"],
            link=OfferLink("Offer page", price[2]),
        ),
    )
