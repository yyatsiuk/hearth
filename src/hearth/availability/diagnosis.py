"""Describe only rejections observed on this search page."""

from collections import Counter
from collections.abc import Iterable

from hearth.availability.offers import Offer
from hearth.availability.query import Lookup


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
        return [], missing
    # Prefer an actionable filter on a verified local offer over unrelated nearby properties.
    filters = {key: n for key, n in rejected.items() if key not in {"property_name", "destination"}}
    if filters:
        field, count = max(filters.items(), key=lambda item: item[1])
        return [], removed(field, count)
    if "property_name" in rejected:
        return [], f"No dated offer matched property_name {trip.property_name!r}."
    return [], place_mismatch(trip)
