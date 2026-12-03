"""Discover the property's own booking link and read its public dated rate page."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from hearth.daemon.schemas import ScrapeRequest, SearchRequest
from hearth.models import Document, SearchOptions, SearchResponse
from hearth.offers.availability.hotel_prices import direct_rates
from hearth.offers.availability.hotel_site import (
    property_words,
    public_link,
    publisher_match,
    requested_hotel,
    words,
)
from hearth.offers.availability.result import current, primary, refusal, rows_reply, source
from hearth.offers.availability.stays import named_unavailable

if TYPE_CHECKING:
    from hearth.offers.availability.query import Lookup


@runtime_checkable
class HotelReader(Protocol):
    async def scrape(self, request: ScrapeRequest, /) -> Document: ...
    async def search(self, request: SearchRequest, /) -> SearchResponse: ...


async def _read(client: HotelReader, request: ScrapeRequest, url: str, trip: Lookup) -> Document:
    token = requested_hotel.set((url, trip))
    try:
        return await client.scrape(request.model_copy(update={"url": url}))
    finally:
        requested_hotel.reset(token)


async def read_direct(
    client: HotelReader, trip: Lookup, caller: Literal["cli", "mcp"]
) -> tuple[Document | None, Document | None]:
    request = trip.request(caller)
    results = await client.search(
        SearchRequest(
            cwd=request.cwd,
            source=caller,
            query=f"{trip.property_name} {trip.destination} hotel official website reservations",
            options=SearchOptions(max_results=6),
            fresh=True,
        )
    )
    visited = set()
    site = None
    name = property_words(trip)
    for hit in results.results:
        if (
            not public_link(hit.url)
            or not publisher_match(hit.url, name)
            or f" {name} " not in f" {words(hit.title)} "
        ):
            continue
        host = urlsplit(hit.url).netloc.lower().removeprefix("www.")
        if host in visited:
            continue
        visited.add(host)
        started = monotonic()
        site = await _read(client, request, hit.url, trip)
        if (
            site.ok
            and not site.cached
            and not site.meta.get("read_instead")
            and (url := site.meta.get("travel_hotel_booking"))
            and public_link(url)
        ):
            # A branded reservation subdomain shares the publisher's lookup interval.
            rate_host = (urlsplit(url).hostname or "").lower()
            if rate_host == host or rate_host.endswith("." + host):
                await asyncio.sleep(max(0, started + 10 - monotonic()))
            return site, await _read(client, request, url, trip)
        if len(visited) == 2:
            break
    return site, None


def comparison(
    trip: Lookup, ota: Document, booking: str, site: Document | None, rate: Document | None
) -> str:
    lines = [booking]
    if not site:
        return booking + "\nDirect site unread. No verified public booking link for this property."
    publisher = urlsplit(site.url)._replace(query="", fragment="").geturl()
    lines.append(source(publisher, site))
    if not (url := site.meta.get("travel_hotel_booking")):
        lines.append("Direct site unread. No verified public booking link for this property.")
        return "\n".join(lines)
    if rate:
        lines.append(source(url, rate))
        if not refusal(rate) and current(trip, rate, url):
            offers, basis = direct_rates(trip, rate, url)
            if offers:
                lines.append(
                    rows_reply(trip, rate, [f"Direct site · {basis}"], offers, [], source="Direct")
                )
                lines.append(
                    "Difference unavailable: Booking.com's named search supplied no matching rate."
                    if primary(trip, ota) and not refusal(ota) and named_unavailable(trip, ota)
                    else "Difference unavailable: matching room and rate terms unverified."
                )
                return "\n".join(lines)
    lines.append("Direct site supplied no verified matching rate. Difference unavailable.")
    return "\n".join(lines)
