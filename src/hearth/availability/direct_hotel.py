"""Published rates at the reservation engine linked by Hotel Zephyr's official site."""

import re
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlsplit

from hearth.availability.offers import Offer

if TYPE_CHECKING:
    from hearth.availability.query import Lookup
    from hearth.models import Document


def direct_url(trip: "Lookup") -> str | None:
    if (trip.property_name or "").casefold() not in {
        "hotel zephyr",
        "hotel zephyr san francisco",
    } or trip.destination.casefold() != "san francisco":
        return None
    # The hotel's own Book Now link identifies this property ID at its reservations provider.
    return "https://be.synxis.com/?" + urlencode(
        {
            "hotel": "64626",
            "arrive": str(trip.start),
            "depart": str(trip.end),
            "adult": trip.adults,
            "rooms": 1,
            "currency": "USD",
        }
    )


_RATE = re.compile(
    r"^### \[(Best Flexible Rate|Advance Purchase Non-Refundable|[A-Za-z ]{2,55} Sale)\]\((https://be\.synxis\.com/\?[^)\n]+)\)\n+"
    r"([^#\n]{1,160})\n+\$([1-9]\d{0,4}(?:\.\d{2})?)\n+Per Night\n+"
    r"Including all fees - Excluding Taxes\s*$"
)


def direct_rates(trip: "Lookup", doc: "Document", expected: str) -> list[Offer]:
    if doc.title != "Hotel Zephyr - Fisherman's Wharf - Reservations - Room Availability" or any(
        (trip.max_price, trip.min_rating, trip.distance_m, trip.free_cancellation, trip.breakfast)
    ):
        return []
    # A nightly quote before taxes cannot establish the caller's all-in nightly cap.
    wanted = parse_qs(urlsplit(expected).query) | {"child": ["0"], "productcurrency": ["USD"]}
    rows = []
    for block in re.split(r"(?m)^(?=## )", doc.markdown):
        room, _, body = block.partition("\n")
        if not room.startswith("## ") or len(room) > 150 or "[Room Details](" not in body:
            continue
        for rate in re.split(r"(?m)^(?=### )", body):
            m = _RATE.fullmatch(rate)
            if not m:
                continue
            args = parse_qs(urlsplit(m[2]).query, keep_blank_values=True)
            terms = {
                "Best Flexible Rate": "Best Flexible Rate",
                "Advance Purchase Non-Refundable": (
                    "**NonRefundable**  **Save by booking a non-refundable rate**"
                ),
            }
            if (
                not (
                    m[3] == terms.get(m[1])
                    or (
                        m[1].endswith(" Sale")
                        and re.fullmatch(r"\*\*LIMITED TIME OFFER\*\*  \*\*\d{1,2}% Off\*\*", m[3])
                    )
                )
                or any(args.get(k) != v for k, v in wanted.items())
                or set(args) - (wanted.keys() | {"chain", "locale", "level"})
            ):
                continue
            rows.append(Offer(Decimal(m[4]), f"{room[3:]} · {m[1]}"))
    return list(dict.fromkeys(rows))
