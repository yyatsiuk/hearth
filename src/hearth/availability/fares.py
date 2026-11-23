"""A dated KAYAK details link prices exactly the legs immediately preceding it."""

import re
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from hearth.availability.compare import fare_key
from hearth.availability.offers import Offer
from hearth.availability.query import Lookup
from hearth.models import Document

_TIME = r"(?:1[0-2]|[1-9]):[0-5]\d [ap]m"
_LEG = re.compile(
    rf"(?P<number>[12])\. (?:\[ \]\n\n   )?(?P<times>{_TIME}(?:\+\d)? \u2013 {_TIME}(?:\+\d)?)\n\n"
    r"   (?P<carrier>[^\n]{1,100})\n\n   (?P<stops>nonstop|[1-9] stops?)\n\n"
    r"(?:   (?P<via>[^\n]{1,400})\n\n)?   (?P<duration>\d{1,3}h \d{2}m)\n\n"
    r"   (?P<origin>[A-Z]{3})\n\n   \\\-\n\n   (?P<destination>[A-Z]{3})\n"
)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?"
_PRICE = re.compile(
    rf"\s*(?:\${_AMOUNT} / person directly with [^\n]+\n\n)?"
    rf"\[\$({_AMOUNT})\]\((https://www\.kayak\.com/flights/[^\s)]+)\)\n"
)


def _short(day: date) -> str:
    return f"{day.month}/{day.day}"


def fares(trip: Lookup, doc: Document) -> list[Offer]:
    origin, dest = str(trip.origin).upper(), trip.destination.upper()
    dates = _short(trip.start) + (f" \u2013 {_short(trip.end)}" if trip.end else "")
    if doc.title != f"{origin} to {dest}, {dates}" or "Prices are per person" not in doc.markdown:
        return []
    routes = [(origin, dest), (dest, origin)] if trip.end else [(origin, dest)]
    path = urlsplit(trip.url).path
    found = []
    for block in re.split(r"(?m)^(?=1\. )", doc.markdown):
        rest = block
        legs: list[re.Match[str]] = []
        for index, route in enumerate(routes, 1):
            leg = _LEG.match(rest)
            if (
                not leg
                or leg["number"] != str(index)
                or leg.group("origin", "destination") != route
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
            if row := _offer(legs, rest, path, doc):
                found.append(row)
    return list(dict.fromkeys(found))


def _offer(legs: list[re.Match[str]], rest: str, path: str, doc: Document) -> Offer | None:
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
        via = re.findall(r"\b([A-Z]{3})(?: (\d+h \d+m))?\b", leg["via"] or "")
        stops = leg["stops"] + (
            " via " + ", ".join(" ".join(filter(None, x)) for x in via) if via else ""
        )
        parts.append(f"{leg['times']} {leg['duration']} {stops} {leg['carrier']}")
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
    return Offer(
        value,
        " / ".join(parts) + (" · " + brand[1] if brand else "") + (" · " + bags if bags else ""),
        key=key,
    )
