"""Shared rules for a current public search and bounded, source-labelled rows."""

import re
from datetime import UTC, timedelta

from hearth.models import Document
from hearth.offers.availability.hotel_history import RecentListings
from hearth.offers.availability.offers import Offer, OfferLink
from hearth.offers.availability.query import Lookup, same_search
from hearth.offers.availability.stays import named_unavailable
from hearth.output.document import render_header
from hearth.output.reply_text import _delimiters

_recent_listings = RecentListings()

_PENDING = re.compile(
    r"\b(?:\d{1,2}% complete\b|0 partners\b|finding train times\b)"
    r"|^\s*spinner\s*$",
    re.I | re.M,
)


def current(trip: Lookup, doc: Document, url: str) -> bool:
    return (
        doc.ok
        and trip.start >= doc.fetched_at.date() - timedelta(days=1)
        and not doc.cached
        and not doc.meta.get("read_instead")
        and doc.tier in {"browser", "direct"}
        and same_search(doc.final_url, url)
    )


def primary(trip: Lookup, doc: Document) -> bool:
    return current(trip, doc, trip.url) and any(same_search(link, trip.url) for link in doc.links)


def rate_limited(doc: Document) -> bool:
    return (
        doc.http_status == 429
        or doc.meta.get("travel_poll_status") == "429"
        or bool(doc.block and doc.block.kind == "rate_limited")
    )


def refusal(doc: Document) -> str:
    if rate_limited(doc):
        return "Rate limited. Stop lookups on this site."
    if doc.block and doc.block.kind == "not_rendered":
        return "Partial page: the source did not finish rendering. No prices confirmed."
    if not doc.ok:
        return render_header(doc)
    if doc.meta.get("travel_poll_only") == "true":
        return ""
    loading = re.search(r"^\s*loading[. …]*\s*$", doc.markdown, re.I | re.M)
    alert_only = doc.meta.get("travel_loading_widget") == "price_alert" and (
        doc.meta.get("travel_flights") or doc.meta.get("travel_cars")
    )
    if (
        _PENDING.search(doc.markdown)
        or (
            doc.url.startswith("https://www.google.com/travel/flights")
            and "Fetching results" in doc.markdown.splitlines()
        )
        or doc.meta.get("travel_pending") == "true"
        or (loading and not alert_only)
    ):
        return "Partial page: the source was still loading. No prices confirmed."
    return ""


def source(url: str, doc: Document) -> str:
    stamp = doc.fetched_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return f"{url} · {stamp}"


def _link(row: Offer, trip: Lookup) -> str:
    link = row.link
    if link is None and trip.kind in {"flight", "car", "hotel"}:
        link = OfferLink("Search page", trip.url)
    return f" · {link.kind}: {link.url}" if link else ""


def rows_reply(  # noqa: PLR0913 - rendering options are keyword-only
    trip: Lookup,
    doc: Document | None,
    header: list[str],
    rows: list[Offer],
    notes: list[str],
    *,
    source: str = "",
    matched: bool = False,
    empty_reason: str = "",
) -> str:
    if trip.sort == "price":
        rows = sorted(rows, key=lambda row: row.price)
    show = rows[: trip.limit]
    if show:
        if trip.kind == "hotel" and not trip.property_name and doc is not None:
            _recent_listings.remember(trip, doc.fetched_at, show)
        scope = "matching fares on both sources" if matched else "readable offers"
        order = "lowest price first" if trip.sort == "price" else "site order"
        header = [*header, f"Showing {len(show)} of {len(rows)} {scope}, {order}."]
    elif trip.kind == "hotel" and doc is not None and (hotel := named_unavailable(trip, doc)):
        if earlier := _recent_listings.previous(trip, doc.fetched_at, hotel):
            stamp = earlier.astimezone(UTC).strftime("%H:%M:%S UTC")
            header = [
                *header,
                f"Booking.com's listing at {stamp} showed a room for this property and stay. "
                "Its named search marks the same property unavailable for these dates and party. "
                "The two reads disagree. Availability is uncertain.",
            ]
        else:
            header = [
                *header,
                "Booking.com marks this property unavailable on its site for this stay and party.",
            ]
    else:
        header = [*header, empty_reason or "No independently matched fares."]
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
                f"- {r.price} · "
                + (f"{source} · " if source else "")
                + " ".join(r.details.split())
                + (f" · {r.tax}" if r.tax and not shared_tax else "")
                + _link(r, trip)
                for r in show
            ),
            end,
        ]
    )
