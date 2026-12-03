"""Read only whole, request-matched public travel offers."""

import asyncio
import time
from typing import Literal, Protocol

from hearth.daemon.schemas import ScrapeRequest
from hearth.models import Document
from hearth.offers.availability.calendar import (
    alaska_prices,
    calendar_answer,
    calendar_dates,
    calendar_months,
)
from hearth.offers.availability.cars import car_selection
from hearth.offers.availability.diagnosis import removed
from hearth.offers.availability.direct_hotel import HotelReader, comparison, read_direct
from hearth.offers.availability.flight_results import flight_reply, kayak_offers
from hearth.offers.availability.offers import Offer
from hearth.offers.availability.query import Lookup
from hearth.offers.availability.rail import STATIONS, rail_offers
from hearth.offers.availability.rentals import rentals
from hearth.offers.availability.result import primary as verified_primary
from hearth.offers.availability.result import rate_limited, refusal, rows_reply
from hearth.offers.availability.result import source as source_line
from hearth.offers.availability.stays import stays
from hearth.offers.availability_types import CarClass, Kind, Order

__all__ = ["CarClass", "Kind", "Lookup", "Order", "read_lookup", "render_lookup"]


class LookupReader(Protocol):
    async def scrape(self, request: ScrapeRequest, /) -> Document: ...


# After the first unfinished poll, repeated JFK searches spent another 67 seconds each.
# An unfinished list affects that search. A rate limit applies across the source.
_cool_until: dict[str, float] = {}


def _ready(site: str, url: str) -> bool:
    return time.monotonic() >= max(_cool_until.get(site, 0), _cool_until.get(url, 0))


def _back_off(site: str, page: Document) -> None:
    if rate_limited(page):
        key = site
    elif (page.block and page.block.kind in {"not_rendered", "timeout"}) or refusal(
        page
    ).startswith("Partial page:"):
        key = page.url
    else:
        return
    now = time.monotonic()
    for expired in [k for k, until in _cool_until.items() if until <= now]:
        del _cool_until[expired]
    _cool_until[key] = now + 600


async def _read_calendar(
    client: LookupReader, trip: Lookup, source: Literal["cli", "mcp"]
) -> tuple[Document | None, ...]:
    pages: list[Document | None] = []
    starts: dict[bool, float] = {}
    blocked: set[bool] = set()
    for month in calendar_months(trip):
        for alternate in (False, True):
            if alternate in blocked:
                continue
            # A cross-month range can require a second page from the same airline.
            if alternate in starts:
                await asyncio.sleep(max(0, starts[alternate] + 10 - time.monotonic()))
            starts[alternate] = time.monotonic()
            doc = await client.scrape(month.request(source, comparison=alternate))
            pages.append(doc)
            if rate_limited(doc):
                blocked.add(alternate)
            if not alternate and set(calendar_dates(month)).issubset(alaska_prices(month, doc)):
                break
    if (url := trip.flexible_week_url) and _ready("KAYAK", url):
        request = trip.request(source)
        page = await client.scrape(
            request.model_copy(
                update={"url": url, "options": request.options.model_copy(update={"timeout_s": 70})}
            )
        )
        _back_off("KAYAK", page)
        pages.append(page)
    return tuple(pages) if len(pages) > 1 else (pages[0], None)


async def read_lookup(
    client: LookupReader, trip: Lookup, source: Literal["cli", "mcp"]
) -> tuple[Document | None, ...]:
    if trip.kind == "calendar":
        return await _read_calendar(client, trip, source)
    if trip.kind != "flight":
        doc = await client.scrape(trip.request(source))
        if trip.kind == "hotel" and trip.compare and isinstance(client, HotelReader):
            return doc, *await read_direct(client, trip, source)
        return doc, None
    primary = other = None
    if _ready("KAYAK", trip.url):
        primary = await client.scrape(trip.request(source))
        _back_off("KAYAK", primary)
    if _ready("Google Flights", trip.comparison_url) and (
        trip.compare
        or primary is None
        or refusal(primary)
        or not verified_primary(trip, primary)
        or not (await asyncio.to_thread(kayak_offers, trip, primary))[0]
    ):
        other = await client.scrape(trip.request(source, comparison=True))
        _back_off("Google Flights", other)
    return primary, other


def _offers(trip: Lookup, doc: Document) -> tuple[list[Offer], str, str]:
    if trip.kind == "car":
        rows, why = car_selection(
            doc.meta.get("travel_cars", ""),
            trip.url,
            trip.adults,
            trip.car_class,
            trip.max_price,
            doc.markdown,
        )
        basis = (
            f"{trip.destination.upper()} pickup {trip.pickup_hour:02}:00"
            f" / return {trip.dropoff_hour:02}:00 local"
            f" · USD vehicle total · seats for {trip.adults}"
            " · driver age unspecified"
        )
    elif trip.kind == "train":
        rows = rail_offers(
            doc.meta.get("travel_rail", ""),
            STATIONS[str(trip.origin).lower()],
            STATIONS[trip.destination.lower()],
            trip.start,
        )
        basis = f"{trip.origin}→{trip.destination} · direct · GBP per adult · 1 adult · local times"
        why = "The source supplied no verifiable direct fare for these stations and date."
        if rows and trip.max_price is not None:
            why = removed("max_price", len(rows))
            rows = [row for row in rows if row.price <= trip.max_price]
    else:
        rows, why = rentals(trip, doc) if trip.kind == "rental" else stays(trip, doc)
        total = "stay incl. known extras" if trip.kind == "hotel" else "stay total"
        basis = f"USD {total} · average/night · {trip.adults} adult" + (
            "s" if trip.adults > 1 else ""
        )
        basis += " · one room" if trip.kind == "hotel" else " · entire home"
        if trip.stay_place.airport:
            basis += f" · stays in {trip.stay_place.city_state}"
        if trip.kind == "rental" and trip.end:
            nights = (trip.end - trip.start).days
            basis += f" · Airbnb search quote for {nights} night" + ("s" if nights != 1 else "")
            if "Prices include all fees" in doc.markdown.splitlines():
                basis += " · fees included"
    return rows, basis, why


def render_lookup(
    trip: Lookup, doc: Document | None, other: Document | None = None, *extra: Document | None
) -> str:
    if trip.unsupported:
        return trip.unsupported
    if trip.kind == "flight":
        return flight_reply(trip, doc, other)
    assert doc is not None
    if trip.kind == "calendar":
        return calendar_answer(trip, doc, other, *extra)
    if trip.kind == "hotel" and trip.compare:
        return comparison(trip, doc, _primary_reply(trip, doc), other, extra[0] if extra else None)
    return _primary_reply(trip, doc)


def _primary_reply(trip: Lookup, doc: Document) -> str:
    header = [source_line(trip.url, doc)]
    if why := refusal(doc):
        return "\n".join([*header, "No confirmed options.", why])
    if not verified_primary(trip, doc):
        reason = f"The source did not confirm destination {trip.destination!r} and these dates."
        return "\n".join([*header, reason])
    rows, basis, why = _offers(trip, doc)
    header.append(
        (f"{trip.start} to {trip.end}" if trip.end else f"{trip.start} one way") + f" · {basis}"
    )
    return rows_reply(trip, doc, header, rows, [], empty_reason=why)
