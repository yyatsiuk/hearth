"""KAYAK's numbered itineraries. Only the linked price immediately after the legs applies."""

import re
from datetime import date

from hearth.availability.compare import FareKey, fare_key
from hearth.availability.query import Lookup
from hearth.models import Document

_TIME = r"(?:1[0-2]|[1-9]):[0-5]\d [ap]m"
_LEG = re.compile(
    rf"(?P<number>[12])\. (?:\[ \]\n\n   )?(?P<times>{_TIME}(?:\+\d)? \u2013 {_TIME}(?:\+\d)?)\n\n"
    r"   (?P<carrier>[^\n]{1,100})\n\n   (?P<stops>nonstop|[1-9] stops?)\n\n"
    r"(?:   [^\n]{1,400}\n\n)?   \d{1,2}h \d{2}m\n\n"
    r"   (?P<origin>[A-Z]{3})\n\n   \\-\n\n   (?P<destination>[A-Z]{3})\n"
)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?"
_PRICE = re.compile(
    rf"\s*(?:\${_AMOUNT} / person directly with [^\n]+\n\n)?"
    rf"\[\$({_AMOUNT})\]\(https://www\.kayak\.com/(?:book/flight\?|flights/)[^\n]*\)\s*\n"
)


def _short(day: date) -> str:
    return f"{day.month}/{day.day}"


def fares(trip: Lookup, doc: Document, matching: set[FareKey] | None = None) -> list[str]:
    origin, dest = str(trip.origin).upper(), trip.destination.upper()
    dates = _short(trip.start) + (f" \u2013 {_short(trip.end)}" if trip.end else "")
    if doc.title != f"{origin} to {dest}, {dates}" or "Prices are per person" not in doc.markdown:
        return []
    routes = [(origin, dest), (dest, origin)] if trip.end else [(origin, dest)]
    found: list[str] = []
    for block in re.split(r"(?m)^(?=1\. )", doc.markdown):
        segments = []
        rest = block
        for index, route in enumerate(routes, 1):
            leg = _LEG.match(rest)
            if (
                not leg
                or leg["number"] != str(index)
                or leg.group("origin", "destination") != route
            ):
                break
            segments.append(leg)
            rest = rest[leg.end() :]
        else:
            if price := _PRICE.match(rest):
                first = segments[0]
                if (
                    matching is not None
                    and fare_key(
                        origin, dest, first["times"], first["carrier"], first["stops"], price[1]
                    )
                    not in matching
                ):
                    continue
                # The line immediately after the priced offer is the source's fare brand.
                brand = re.match(r"([^\n\[\]]{1,65})\n\n\[Select\]", rest[price.end() :])
                label = f" · {brand[1]}" if brand else ""
                details = [
                    f"{s['origin']} → {s['destination']} {s['times']} "
                    f"({s['carrier']}, {s['stops']})"
                    for s in segments
                ]
                found.append(
                    f"{' / '.join(details)} · USD {price[1]} per person for the itinerary{label}"
                )
    return list(dict.fromkeys(found))
