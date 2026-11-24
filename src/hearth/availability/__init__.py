"""Read only whole, request-matched public travel offers."""

import asyncio
import time
from typing import Literal, Protocol

from hearth.availability.calendar import (
    alaska_prices,
    calendar_answer,
    calendar_dates,
    calendar_months,
)
from hearth.availability.cars import car_offers
from hearth.availability.direct_hotel import direct_rates, direct_url
from hearth.availability.flight_results import flight_reply, kayak_offers
from hearth.availability.offers import Offer
from hearth.availability.query import Lookup
from hearth.availability.rail import STATIONS, rail_offers
from hearth.availability.rentals import rentals
from hearth.availability.result import current, refusal, rows_reply
from hearth.availability.result import primary as verified_primary
from hearth.availability.result import source as source_line
from hearth.availability.stays import named_unavailable, stays
from hearth.availability_types import CarClass, Kind, Order
from hearth.daemon.schemas import ScrapeRequest
from hearth.models import Document

__all__ = ["CarClass", "Kind", "Lookup", "Order", "read_lookup", "render_lookup"]


class LookupReader(Protocol):
    async def scrape(self, request: ScrapeRequest, /) -> Document: ...


# After the first unfinished poll, repeated JFK searches spent another 67 seconds each.
# Remember the source, never a quote. The next attempt after expiry is a fresh public read.
_cool_until: dict[str, float] = {}


def _unfinished(doc: Document) -> bool:
    return (
        doc.http_status == 429
        or bool(doc.block and doc.block.kind in {"rate_limited", "not_rendered", "timeout"})
        or refusal(doc).startswith("Partial page:")
    )


def _ready(site: str) -> bool:
    return time.monotonic() >= _cool_until.get(site, 0)


def _back_off(site: str, page: Document) -> None:
    if _unfinished(page):
        _cool_until[site] = time.monotonic() + 600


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
            if doc.http_status == 429 or (doc.block and doc.block.kind == "rate_limited"):
                blocked.add(alternate)
            if not alternate and set(calendar_dates(month)).issubset(alaska_prices(month, doc)):
                break
    if (url := trip.flexible_week_url) and _ready("KAYAK"):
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
        if trip.kind == "hotel" and trip.compare and direct_url(trip):
            return doc, await client.scrape(trip.request(source, comparison=True))
        return doc, None
    primary = other = None
    if _ready("KAYAK"):
        primary = await client.scrape(trip.request(source))
        _back_off("KAYAK", primary)
    if _ready("Google Flights") and (
        trip.compare
        or primary is None
        or refusal(primary)
        or not verified_primary(trip, primary)
        or not (await asyncio.to_thread(kayak_offers, trip, primary))[0]
    ):
        other = await client.scrape(trip.request(source, comparison=True))
        _back_off("Google Flights", other)
    return primary, other


def _offers(trip: Lookup, doc: Document) -> tuple[list[Offer], str]:
    if trip.kind == "car":
        rows = car_offers(
            doc.meta.get("travel_cars", ""), trip.url, trip.adults, trip.car_class == "suv"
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
    else:
        rows = rentals(trip, doc) if trip.kind == "rental" else stays(trip, doc)
        total = "stay incl. known extras" if trip.kind == "hotel" else "stay total"
        basis = f"USD {total} · average/night · {trip.adults} adult" + (
            "s" if trip.adults > 1 else ""
        )
        basis += " · one room" if trip.kind == "hotel" else " · entire home"
        if trip.kind == "rental" and "Prices include all fees" in doc.markdown.splitlines():
            basis += " · fees included"
        elif trip.kind == "rental":
            basis += " · fees not stated"
    if trip.kind in {"car", "train"} and trip.max_price is not None:
        rows = [r for r in rows if r.price <= trip.max_price]
    return rows, basis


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
        return _hotel_comparison(trip, doc, other)
    return _primary_reply(trip, doc)


def _primary_reply(trip: Lookup, doc: Document) -> str:
    header = [source_line(trip.url, doc)]
    if why := refusal(doc):
        return "\n".join([*header, "No confirmed options.", why])
    if not verified_primary(trip, doc):
        return "\n".join([*header, "No confirmed options for the requested search."])
    rows, basis = _offers(trip, doc)
    header.append(
        (f"{trip.start} to {trip.end}" if trip.end else f"{trip.start} one way") + f" · {basis}"
    )
    return rows_reply(trip, doc, header, rows, [])


def _hotel_comparison(trip: Lookup, doc: Document, other: Document | None) -> str:
    booking = _primary_reply(trip, doc)
    if not (url := direct_url(trip)) or other is None:
        return booking + "\nDirect site unread. No verified reservation source for this property."
    header = [booking, source_line(url, other)]
    if issue := refusal(other):
        header.append(issue)
    elif current(trip, other, url):
        rows = direct_rates(trip, other, url)
        if rows:
            header.append("Hotel Zephyr direct · USD per night · all fees included, taxes excluded")
            header.append(rows_reply(trip, other, [], rows, [], source="Hotel Zephyr"))
            header.append(
                "Difference unavailable: Booking.com lists no rate for this stay."
                if verified_primary(trip, doc) and not refusal(doc) and named_unavailable(trip, doc)
                else "No comparable difference: direct rates exclude taxes and quote per night."
            )
            return "\n".join(header)
    header.append("Direct site supplied no verified matching rate. Difference unavailable.")
    return "\n".join(header)
