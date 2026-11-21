"""Read fresh public availability and keep each amount attached to its source offer."""

import re
from datetime import UTC, timedelta
from typing import Literal

from hearth.availability.compare import google_fares
from hearth.availability.fares import fares
from hearth.availability.query import Kind, Lookup, same_search
from hearth.availability.stays import stays
from hearth.daemon.client import ServiceClient
from hearth.document_output import _delimiters, render_header
from hearth.models import Document

__all__ = ["Kind", "Lookup", "read_lookup", "render_lookup"]


def _current(trip: Lookup, doc: Document, url: str) -> bool:
    return (
        doc.ok
        and trip.start >= doc.fetched_at.date() - timedelta(days=1)
        and not doc.cached
        and not doc.meta.get("read_instead")
        and doc.tier in {"browser", "direct"}
        and same_search(doc.final_url, url)
    )


def _primary(trip: Lookup, doc: Document) -> bool:
    return _current(trip, doc, trip.url) and any(same_search(link, trip.url) for link in doc.links)


async def read_lookup(
    client: ServiceClient, trip: Lookup, source: Literal["cli", "mcp"]
) -> tuple[Document, Document | None]:
    doc = await client.scrape(trip.request(source))
    other = None
    if trip.compare and _primary(trip, doc) and not _refusal(doc) and fares(trip, doc):
        other = await client.scrape(trip.request(source, comparison=True))
    return doc, other


def _source(url: str, doc: Document) -> str:
    at = doc.fetched_at.astimezone(UTC).isoformat(timespec="seconds")
    return f"Source: {url}\nRead: {at}"


def _refusal(doc: Document) -> str:
    if doc.http_status == 429 or (doc.block and doc.block.kind == "rate_limited"):
        return "Rate limited. Stop lookups on this site."
    return render_header(doc) if not doc.ok else ""


def render_lookup(trip: Lookup, doc: Document, other: Document | None = None) -> str:
    header = _source(trip.url, doc)
    if why := _refusal(doc):
        return f"{header}\nNo confirmed options.\n{why}"
    if not _primary(trip, doc):
        return f"{header}\nNo confirmed options for the requested search."
    matching = None
    if trip.compare:
        if other is None:
            return f"{header}\nNo comparable fares on the primary page. Second source unread."
        header += "\n" + _source(trip.comparison_url, other)
        if why := _refusal(other):
            return f"{header}\nNo independently matched fares.\n{why}"
        matching = (
            google_fares(other, trip.start) if _current(trip, other, trip.comparison_url) else set()
        )
    options = fares(trip, doc, matching) if trip.kind == "flight" else stays(trip, doc)
    if not options:
        return (
            f"{header}\nNo independently matched fares."
            if trip.compare
            else f"{header}\nNo confirmed options. The page did not establish priced offers "
            "for the requested dates and party."
        )
    limit = 5
    scope = "matching fares on both sources" if trip.compare else "readable offers from one source"
    lines = [header, f"Showing {min(len(options), limit)} of {len(options)} {scope}."]
    if len(options) < limit or re.search(r"\b\d{1,2}% complete\.", doc.markdown[:100], re.I):
        lines.append("Partial results. Other offers may be available.")
    if trip.kind == "flight":
        dates = f"Depart {trip.start}" + (f", return {trip.end}." if trip.end else " (one way).")
        lines.append(dates)
        lines.append(
            "Local departure and arrival times. KAYAK tax treatment unspecified."
            + (" Baggage fees excluded." if "do not include baggage fees" in doc.markdown else "")
        )
        if trip.compare:
            lines.append(
                "Google includes required taxes and fees. Fare brand is from KAYAK. "
                "Airline, times, stops and USD price match."
            )
    else:
        lines.append(
            f"{trip.start} to {trip.end}, {trip.adults} adult(s), one room. Hotel filter applied."
        )
    begin, end = _delimiters("offer details")
    return "\n".join([*lines, begin, *(f"- {option}" for option in options[:limit]), end])
