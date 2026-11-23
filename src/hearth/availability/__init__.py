"""Read only whole, request-matched public travel offers."""

import asyncio
import re
from datetime import UTC, timedelta
from typing import Literal, Protocol

from hearth.availability.calendar import calendar_answer
from hearth.availability.cars import car_offers
from hearth.availability.compare import FareKey, google_fares
from hearth.availability.fares import fares
from hearth.availability.offers import Offer
from hearth.availability.query import Lookup, same_search
from hearth.availability.rail import STATIONS, rail_offers
from hearth.availability.rentals import rentals
from hearth.availability.stays import named_unavailable, stays
from hearth.availability_types import CarClass, Kind, Order
from hearth.daemon.schemas import ScrapeRequest
from hearth.document_output import _delimiters, render_header
from hearth.models import Document

__all__ = ["CarClass", "Kind", "Lookup", "Order", "read_lookup", "render_lookup"]

_PENDING = re.compile(
    r"\b(?:\d{1,2}% complete\b|0 partners\b|finding train times\b)"
    r"|^\s*spinner\s*$",
    re.I | re.M,
)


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


def _refusal(doc: Document) -> str:
    if doc.http_status == 429 or (doc.block and doc.block.kind == "rate_limited"):
        return "Rate limited. Stop lookups on this site."
    if doc.block and doc.block.kind == "not_rendered":
        return "Partial page: the source did not finish rendering. No prices confirmed."
    if not doc.ok:
        return render_header(doc)
    loading = re.search(r"^\s*loading[. …]*\s*$", doc.markdown, re.I | re.M)
    alert_only = doc.meta.get("travel_loading_widget") == "price_alert" and (
        doc.meta.get("travel_flights") or doc.meta.get("travel_cars")
    )
    if (
        _PENDING.search(doc.markdown)
        or doc.meta.get("travel_pending") == "true"
        or (loading and not alert_only)
    ):
        return "Partial page: the source was still loading. No prices confirmed."
    return ""


class LookupReader(Protocol):
    async def scrape(self, request: ScrapeRequest, /) -> Document: ...


def _compare_primary(trip: Lookup, doc: Document) -> bool:
    return _primary(trip, doc) and not _refusal(doc) and bool(_offers(trip, doc)[0])


async def read_lookup(
    client: LookupReader, trip: Lookup, source: Literal["cli", "mcp"]
) -> tuple[Document, Document | None]:
    doc = await client.scrape(trip.request(source))
    if trip.compare and not trip.end and await asyncio.to_thread(_compare_primary, trip, doc):
        return doc, await client.scrape(trip.request(source, comparison=True))
    return doc, None


def _source(url: str, doc: Document) -> str:
    stamp = doc.fetched_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return f"{url} · {stamp}"


def _comparison(
    options: list[Offer], matches: set[FareKey], *, unavailable: bool
) -> tuple[list[Offer], str]:
    kept = [row for row in options if row.key in matches]
    dropped = [row for row in options if row.key not in matches]
    if not dropped:
        return kept, "Dropped 0."
    low = min(dropped, key=lambda row: row.price)
    assert low.key
    prices = sorted({key.usd for key in matches if key[:-1] == low.key[:-1]})
    google = "/".join(str(v) for v in prices) or (
        "unavailable" if unavailable else "no matching schedule price"
    )
    return kept, (
        f"Dropped {len(dropped)}. Cheapest: {low.carrier or low.key.carrier} {low.key.times}, "
        f"{low.key.stops} · KAYAK {low.price}, Google {google}."
    )


def _offers(trip: Lookup, doc: Document) -> tuple[list[Offer], str]:
    if trip.kind == "car":
        rows = car_offers(
            doc.meta.get("travel_cars", ""), trip.url, trip.adults, trip.car_class == "suv"
        )
        basis = (
            f"{trip.destination.upper()} pickup {trip.pickup_hour:02}:00"
            f" / return {trip.dropoff_hour:02}:00 local"
            f" · USD vehicle total · seats for {trip.adults} · driver age and taxes unspecified"
        )
    elif trip.kind == "train":
        rows = rail_offers(
            doc.meta.get("travel_rail", ""),
            STATIONS[str(trip.origin).lower()],
            STATIONS[trip.destination.lower()],
            trip.start,
        )
        basis = (
            f"{trip.origin}→{trip.destination} · direct · GBP per adult · 1 adult"
            " · local times · fees unspecified"
        )
    elif trip.kind == "flight":
        rows = fares(trip, doc)
        route = f"{str(trip.origin).upper()}→{trip.destination.upper()}"
        if trip.end:
            route += f" / {trip.destination.upper()}→{str(trip.origin).upper()}"
        basis = f"{route} · USD per person · 1 adult · local times · KAYAK taxes unspecified"
        if "do not include baggage fees" in doc.markdown:
            basis += " · bag fees extra unless shown"
    else:
        rows = rentals(trip, doc) if trip.kind == "rental" else stays(trip, doc)
        total = "stay incl. known extras" if trip.kind == "hotel" else "stay total"
        basis = f"USD {total} · average/night · {trip.adults} adult" + (
            "s" if trip.adults > 1 else ""
        )
        basis += " · one room" if trip.kind == "hotel" else " · entire home"
        if trip.kind == "rental" and "Prices include all fees" in doc.markdown:
            basis += " · fees included"
    if trip.kind in {"flight", "car", "train"} and trip.max_price is not None:
        rows = [r for r in rows if r.price <= trip.max_price]
    return rows, basis


def render_lookup(trip: Lookup, doc: Document, other: Document | None = None) -> str:
    if trip.unsupported:
        return trip.unsupported
    header = [_source(trip.url, doc)]
    if why := _refusal(doc):
        return "\n".join([*header, "No confirmed options.", why])
    if not _primary(trip, doc):
        return "\n".join([*header, "No confirmed options for the requested search."])
    if trip.kind == "calendar":
        return "\n".join([*header, calendar_answer(trip, doc)])
    rows, basis = _offers(trip, doc)
    dates = str(trip.start) + (f" to {trip.end}" if trip.end else " one way")
    header.append(f"{dates} · {basis}")
    notes = []
    if trip.compare and trip.end:
        notes.append(
            "KAYAK only. Round-trip comparison unsupported: "
            "no independent paired fare source verified."
        )
    elif trip.compare:
        if other is None:
            return "\n".join(
                [*header, "No comparable fares on the primary page. Second source unread."]
            )
        header.append(_source(trip.comparison_url, other))
        issue = _refusal(other)
        if not issue and not _current(trip, other, trip.comparison_url):
            issue = "Second source did not confirm the requested search."
        matches = set() if issue else google_fares(other, trip.start)
        if not matches and not issue:
            issue = "Google supplied no dated, comparable fares for one adult."
        rows, note = _comparison(rows, matches, unavailable=bool(issue))
        notes.append(note)
        header.append(
            issue or "Google includes required taxes and fees. Fare brand and bags from KAYAK."
        )
    return _rows_reply(trip, doc, header, rows, notes)


def _rows_reply(
    trip: Lookup, doc: Document, header: list[str], rows: list[Offer], notes: list[str]
) -> str:
    if trip.sort == "price":
        rows = sorted(rows, key=lambda row: row.price)
    show = rows[: trip.limit]
    if show:
        scope = (
            "matching fares on both sources" if trip.compare and not trip.end else "readable offers"
        )
        order = "lowest price first" if trip.sort == "price" else "site order"
        header.append(f"Showing {len(show)} of {len(rows)} {scope}, {order}.")
    elif trip.kind == "hotel" and named_unavailable(trip, doc):
        header.append(
            "Booking.com marks this property unavailable on its site for this stay and party."
        )
    else:
        header.append(
            "No independently matched fares."
            if trip.compare and not trip.end
            else "No confirmed options matched the dates, party, place and filters."
        )
    shared_tax = show[0].tax if show and all(r.tax == show[0].tax for r in show) else ""
    if not show and not notes:
        return "\n".join(header)
    begin, end = _delimiters("offer details")
    return "\n".join(
        [
            *header,
            begin,
            *([shared_tax] if shared_tax else []),
            *notes,
            *(
                f"- {r.price} · {' '.join(r.details.split())}"
                + (f" · {r.tax}" if r.tax and not shared_tax else "")
                for r in show
            ),
            end,
        ]
    )
