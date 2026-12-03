"""Recent city listing rows shown by this daemon, retaining identity only."""

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from threading import Lock
from time import monotonic

from hearth.offers.availability.offers import HotelProperty, Offer
from hearth.offers.availability.places import city_key
from hearth.offers.availability.query import Lookup

# Enough for a follow-up named search. A listing is never a source of current prices.
_WINDOW = timedelta(minutes=10)


@dataclass(frozen=True)
class _Listing:
    stay: tuple[str, date, date | None, int]
    state: str
    hotels: frozenset[HotelProperty]
    fetched: datetime
    expires: float


def _stay(trip: Lookup) -> tuple[str, date, date | None, int]:
    # Only one room and zero children are supported, and both are checked on each card.
    return city_key(trip.stay_place.city), trip.start, trip.end, trip.adults


class RecentListings:
    def __init__(self) -> None:
        self._listings: deque[_Listing] = deque(maxlen=32)
        self._lock = Lock()

    def remember(self, trip: Lookup, fetched: datetime, shown: list[Offer]) -> None:
        hotels = frozenset(row.hotel for row in shown if row.hotel is not None)
        if hotels:
            with self._lock:
                self._listings.append(
                    _Listing(
                        _stay(trip),
                        trip.stay_place.state,
                        hotels,
                        fetched,
                        monotonic() + _WINDOW.total_seconds(),
                    )
                )

    def previous(self, trip: Lookup, fetched: datetime, hotel: HotelProperty) -> datetime | None:
        stay, state = _stay(trip), trip.stay_place.state
        with self._lock:
            now = monotonic()
            while self._listings and self._listings[0].expires <= now:
                self._listings.popleft()
            # Concurrent render calls can finish in a different order from the captures.
            return max(
                (
                    row.fetched
                    for row in self._listings
                    if row.stay == stay
                    and hotel in row.hotels
                    and (not row.state or not state or row.state == state)
                    and timedelta(0) <= fetched - row.fetched <= _WINDOW
                ),
                default=None,
            )
