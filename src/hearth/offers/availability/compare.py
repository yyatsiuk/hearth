"""Compare a one-way KAYAK fare with a dated public Google Flights results card."""

import base64
import re
from datetime import date
from decimal import Decimal
from typing import NamedTuple
from urllib.parse import urlencode

from hearth.models import Document


class FareKey(NamedTuple):
    origin: str
    destination: str
    times: str
    carrier: str
    stops: str
    usd: Decimal


def fare_key(origin: str, dest: str, times: str, carrier: str, stops: str, usd: str) -> FareKey:
    # Google abbreviates "American Airlines" to "American". Keep multi-carrier labels intact.
    return FareKey(
        origin,
        dest,
        times.lower(),
        carrier.casefold().removesuffix(" airlines"),
        stops.lower(),
        Decimal(usd.replace(",", "")),
    )


def _varint(value: int) -> bytes:
    buf = bytearray()
    while value >= 128:
        buf.append(128 | (value & 127))
        value >>= 7
    buf.append(value)
    return bytes(buf)


def _field(number: int, value: int | bytes) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def google_url(origin: str, destination: str, departure: date) -> str:
    """Google's public share link encodes the date, airports, one adult and one-way trip."""

    def airport(code: str) -> bytes:
        return _field(1, 1) + _field(2, code.upper().encode("ascii"))

    leg = (
        _field(2, departure.isoformat().encode())
        + _field(13, airport(origin))
        + _field(14, airport(destination))
    )
    selector = b"".join(
        (
            _field(1, 28),
            _field(2, 2),
            _field(3, leg),
            _field(8, 1),
            _field(9, 1),
            _field(14, 1),
            _field(16, 1),
            _field(17, _field(1, (1 << 64) - 1)),
            _field(19, 2),
        )
    )
    return "https://www.google.com/travel/flights/search?" + urlencode(
        {
            "tfs": base64.urlsafe_b64encode(selector).decode().rstrip("="),
            "tfu": "EgYIABABGAA",
            "hl": "en",
            "curr": "USD",
        }
    )


_TIME = r"(?:1[0-2]|[1-9]):[0-5]\d [AP]M"
_CARD = re.compile(
    rf"^- (?P<depart>{_TIME})\n\n  (?P=depart) on (?P<day>[^\n]+)\n\n"
    rf" +\u2013 (?P<arrive>{_TIME}(?:\\\+\d)?)\n\n  [^\n]+\n\n  (?P<air>[^\n]+)\n\n"
    r"  \d+ (?:hr|min)[^\n]*\n\n  (?P<origin>[A-Z]{3})\n\n  [^\n]+\n\n  \u2013\n\n"
    r"  (?P<dest>[A-Z]{3})\n\n  [^\n]+\n\n  (?P<stops>Nonstop|[1-9] stops?)\n",
    re.M,
)


def google_fares(doc: Document, departure: date) -> set[FareKey]:
    md = doc.markdown
    lines = md.splitlines()
    if (
        "### Top flights" not in lines
        or "### Top departing flights" in lines
        or "Prices include required taxes + fees for 1 adult." not in md
        or f"departing {departure.isoformat()}" not in md
        or not (doc.title or "").endswith(" | Google Flights")
    ):
        return set()
    day = departure.strftime("%a, %b ") + str(departure.day)
    found = set()
    for block in re.split(r"(?m)^(?=- )", md):
        card = _CARD.match(block)
        if not card or card["day"] != day:
            continue
        # The summary ends before the expanded itinerary, which repeats its price and times.
        summary, boundary, _detail = block.partition("\n  Departure")
        amounts = re.findall(
            r"^  \$((?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?)$", summary, re.M
        )
        if boundary and len(amounts) == 1 and "  round trip" not in summary.splitlines():
            arrival = card["arrive"].replace("\\+", "+")
            found.add(
                fare_key(
                    card["origin"],
                    card["dest"],
                    f"{card['depart']} \u2013 {arrival}",
                    card["air"],
                    card["stops"],
                    amounts[0],
                )
            )
    return found
