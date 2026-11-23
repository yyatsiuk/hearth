"""Read only whole, request-matched public travel offers."""

import re
from datetime import UTC, timedelta
from typing import Literal

from hearth.availability.calendar import calendar_answer
from hearth.availability.compare import FareKey, google_fares
from hearth.availability.fares import fares
from hearth.availability.offers import Offer
from hearth.availability.query import Kind, Lookup, Order, same_search
from hearth.availability.rail import STATIONS, rail_offers
from hearth.availability.rentals import rentals
from hearth.availability.stays import stays
from hearth.daemon.client import ServiceClient
from hearth.document_output import _delimiters, render_header
from hearth.models import Document

__all__ = ["Kind", "Lookup", "Order", "read_lookup", "render_lookup"]

_PENDING = re.compile(
    r"\b(?:\d{1,2}% complete\b|0 partners\b|finding train times\b)"
    r"|^\s*(?:loading[. …]*|spinner)\s*$",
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
    if _PENDING.search(doc.markdown) or doc.meta.get("travel_pending") == "true":
        return "Partial page: the source was still loading. No prices confirmed."
    return ""


async def read_lookup(
    client: ServiceClient, trip: Lookup, source: Literal["cli", "mcp"]
) -> tuple[Document, Document | None]:
    doc = await client.scrape(trip.request(source))
    if (
        trip.compare
        and not trip.end
        and _primary(trip, doc)
        and not _refusal(doc)
        and fares(trip, doc)
    ):
        return doc, await client.scrape(trip.request(source, comparison=True))
    return doc, None


def _source(url: str, doc: Document) -> str:
    stamp = doc.fetched_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return f"{url} · {stamp}"


def _comparison(options: list[Offer], matches: set[FareKey]) -> tuple[list[Offer], str]:
    kept = [row for row in options if row.key in matches]
    dropped = [row for row in options if row.key not in matches]
    if not dropped:
        return kept, "Dropped 0."
    low = min(dropped, key=lambda row: row.price)
    assert low.key
    prices = sorted({key.usd for key in matches if key[:-1] == low.key[:-1]})
    google = "/".join(str(v) for v in prices) if prices else "no matching schedule price"
    return kept, (
        f"Dropped {len(dropped)}. Cheapest: {low.key.carrier} {low.key.times}, "
        f"{low.key.stops} · KAYAK {low.price}, Google {google}."
    )


def render_lookup(trip: Lookup, doc: Document, other: Document | None = None) -> str:
    header = [_source(trip.url, doc)]
    if why := _refusal(doc):
        return "\n".join([*header, "No confirmed options.", why])
    if not _primary(trip, doc):
        return "\n".join([*header, "No confirmed options for the requested search."])
    if trip.kind == "calendar":
        return "\n".join([*header, calendar_answer(trip, doc)])
    if trip.kind == "train":
        rows = rail_offers(
            doc.meta.get("travel_rail", ""),
            STATIONS[str(trip.origin).lower()],
            STATIONS[trip.destination.lower()],
            trip.start,
        )
        rows = [r for r in rows if trip.max_price is None or r.price <= trip.max_price]
        basis = (
            f"{trip.origin}→{trip.destination} · direct · GBP per adult · 1 adult"
            " · local times · fees unspecified"
        )
    elif trip.kind == "flight":
        rows = [r for r in fares(trip, doc) if trip.max_price is None or r.price <= trip.max_price]
        route = f"{str(trip.origin).upper()}→{trip.destination.upper()}"
        if trip.end:
            route += f" / {trip.destination.upper()}→{str(trip.origin).upper()}"
        basis = f"{route} · USD per person · 1 adult · local times · KAYAK taxes unspecified"
        if "do not include baggage fees" in doc.markdown:
            basis += " · bag fees extra unless shown"
    else:
        rows = rentals(trip, doc) if trip.kind == "rental" else stays(trip, doc)
        basis = f"USD stay total · calculated average/night · {trip.adults} adult(s)"
        basis += " · one room" if trip.kind == "hotel" else " · entire home"
        if trip.kind == "rental" and "Prices include all fees" in doc.markdown:
            basis += " · fees included"
    dates = str(trip.start) + (f" to {trip.end}" if trip.end else " one way")
    header.append(f"{dates} · {basis}")
    scope = "readable offers"
    notes = []
    if trip.compare and trip.end:
        notes.append(
            "KAYAK only. Round-trip comparison unsupported: "
            "Google did not show paired return itineraries."
        )
    elif trip.compare:
        scope = "matching fares on both sources"
        if other is None:
            return "\n".join(
                [*header, "No comparable fares on the primary page. Second source unread."]
            )
        header.append(_source(trip.comparison_url, other))
        issue = _refusal(other)
        if not issue and not _current(trip, other, trip.comparison_url):
            issue = "Second source did not confirm the requested search."
        matches = set() if issue else google_fares(other, trip.start)
        rows, note = _comparison(rows, matches)
        notes.append(note)
        header.append(
            issue or "Google includes required taxes and fees. Fare brand and bags from KAYAK."
        )
    return _rows_reply(trip, header, rows, scope, notes)


def _rows_reply(
    trip: Lookup, header: list[str], rows: list[Offer], scope: str, notes: list[str]
) -> str:
    if trip.sort == "price":
        rows = sorted(rows, key=lambda row: row.price)
    show = rows[: trip.limit]
    if show:
        order = "lowest price first" if trip.sort == "price" else "site order"
        header.append(f"Showing {len(show)} of {len(rows)} {scope}, {order}.")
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
                f"- {r.price} · {r.details}" + (f" · {r.tax}" if r.tax and not shared_tax else "")
                for r in show
            ),
            end,
        ]
    )
