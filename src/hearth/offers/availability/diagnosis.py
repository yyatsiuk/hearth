"""Describe only rejections observed on this search page."""

from collections import Counter
from collections.abc import Iterable

from hearth.offers.availability.offers import Offer
from hearth.offers.availability.query import Lookup


def place_mismatch(trip: Lookup) -> str:
    return f"Could not match destination {trip.destination!r}. Try a city, e.g. Lisbon."


def removed(filters: str, count: int) -> str:
    return f"{filters} removed {count} offer{'s' if count != 1 else ''}."


def select(
    trip: Lookup, candidates: Iterable[Offer | str | None], *, missing: str
) -> tuple[list[Offer], str]:
    rows: dict[Offer, None] = {}
    rejected: Counter[str] = Counter()
    for candidate in candidates:
        if isinstance(candidate, Offer):
            rows[candidate] = None
        elif isinstance(candidate, str):
            rejected[candidate] += 1
    if rows:
        return list(rows), ""
    if not rejected:
        if trip.kind == "hotel" and trip.property_name:
            return [], (
                f"Booking.com supplied no readable dated offers for {trip.property_name!r}."
            )
        return [], missing
    # Prefer an actionable filter on a verified local offer over unrelated nearby properties.
    filters = {key: n for key, n in rejected.items() if key not in {"property_name", "destination"}}
    if filters:
        field, count = max(filters.items(), key=lambda item: item[1])
        return [], removed(field, count)
    if "property_name" in rejected:
        return [], (
            f"Booking.com returned no dated offer for {trip.property_name!r} in these results. "
            "This search covers no inventory outside Booking.com."
        )
    return [], place_mismatch(trip)
