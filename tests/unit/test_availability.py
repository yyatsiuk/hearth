from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.daemon.schemas import ScrapeRequest
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from tests.support.reply_service import installed_replies


def document(url: str, title: str, markdown: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        title=title,
        markdown=markdown,
        links=(url,),
        fetched_at=datetime(2026, 11, 20, 18, tzinfo=UTC),
    )


def leg(n: int, origin: str, dest: str) -> str:
    return (
        f"{n}. 8:20 pm \u2013 6:15 am+1\n\n   Sample Air\n\n   nonstop\n\n"
        f"   6h 55m\n\n   {origin}\n\n   \\-\n\n   {dest}\n"
    )


def test_fare_belongs_to_same_card_and_both_legs() -> None:
    trip = Lookup(
        kind="flight", destination="JFK", origin="SFO", start="2027-02-09", end="2027-02-16"
    )
    card = leg(1, "SFO", "JFK") + leg(2, "JFK", "SFO")
    body = (
        leg(1, "SFO", "JFK")
        + "\n[$12](https://www.kayak.com/flights/SFO-JFK/2027-02-09/2027-02-16/details/sample)\n\n"
        + card
        + "\n[$340](https://www.kayak.com/flights/SFO-JFK/2027-02-09/2027-02-16/details/sample)\n\n"
        "Economy Cabin\n\n" + "Prices are per person and do not include baggage fees."
    )
    doc = document(trip.url, "SFO to JFK, 2/9 \u2013 2/16", body)
    out = render_lookup(trip, doc)
    assert "- 340 ·" in out and "- 12 ·" not in out
    assert "JFK→SFO" in out and "6:15 am+1" in out and "per person" in out
    assert "- 340 ·" not in render_lookup(trip, doc.model_copy(update={"title": "Cheap fares"}))
    assert "- 340 ·" not in render_lookup(
        trip, doc.model_copy(update={"meta": {"read_instead": "archived copy"}})
    )


@pytest.mark.parametrize(
    "guests,conditions,ok",
    [(2, "", True), (1, "", False), (2, "Sign in for this members-only price", False)],
)
def test_room_dates_guests_current_amount_and_eligibility(
    guests: int, conditions: str, ok: bool
) -> None:
    trip = Lookup(
        kind="hotel", destination="Lisbon", start="2027-02-09", end="2027-02-12", adults=2
    )
    item = "https://www.booking.com/hotel/pt/sample.html?checkin=2027-02-09&checkout=2027-02-12&group_adults=2&no_rooms=1&group_children=0"
    body = (
        "## Property Type\n\n[x]\n\nHotels\n\n"
        f"### [Sample House Opens in new window]({item})\n\n"
        f"[LisbonShow on map]({item})\n\n#### Twin Room\n\n"
        f"3 nights, {guests} adults\n\n$480\n\n$299\n\n"
        f"Original price $480. Current price $299.\n\n{conditions}\n\n"
        f"[See availability]({item})"
    )
    doc = document(trip.url, "Booking.com: Search results: Lisbon. Book your hotel now!", body)
    out = render_lookup(trip, doc)
    assert ("- 299 ·" in out) == ok
    assert ("99.67/night" in out) == ok
    if ok:
        assert "taxes/fees not stated" in out
        with_tax = body.replace(
            "\n[See availability]", "\nIncludes taxes and fees\n[See availability]"
        )
        tax_only = with_tax.replace("Includes taxes and fees", "Taxes included")
        assert "taxes included · fees not stated" in render_lookup(
            trip, doc.model_copy(update={"markdown": tax_only})
        )
        assert "includes taxes and fees" in render_lookup(
            trip, doc.model_copy(update={"markdown": with_tax})
        )
    assert "- 299 ·" not in render_lookup(
        trip, doc.model_copy(update={"markdown": body.replace("[x]", "[ ]")})
    )
    assert "- 480 ·" not in out
    different_offer = body.replace(
        f"[See availability]({item}",
        f"[See availability]({item.replace('sample.html', 'other.html')}",
    )
    assert "- 299 ·" not in render_lookup(
        trip, doc.model_copy(update={"markdown": different_offer})
    )
    assert "- 299 ·" not in render_lookup(
        trip, doc.model_copy(update={"links": (trip.url.replace("USD", "CAD"),)})
    )
    assert "- 299 ·" not in render_lookup(
        trip,
        doc.model_copy(
            update={"markdown": body.replace("checkout=2027-02-12", "checkout=2027-02-15")}
        ),
    )


async def test_empty_primary_tries_two_fresh_public_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[ScrapeRequest] = []

    async def scrape(request: ScrapeRequest) -> Document:
        seen.append(request)
        return document(request.url, "Client Challenge", "")

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool(
        "offers",
        {"kind": "flight", "origin": "SFO", "destination": "JFK", "start": "2027-02-09"},
    )
    assert isinstance(result, CallToolResult)
    assert len(seen) == 2
    req = seen[0]
    assert req.browser == "public" and req.options.fresh and req.options.fallback is False
    assert Path(req.cwd).is_absolute()
    assert any(
        item.type == "text" and "No confirmed options" in item.text for item in result.content
    )


def test_one_way_comparison_requires_same_trip_and_price() -> None:
    trip = Lookup(kind="flight", origin="SFO", destination="JFK", start="2027-02-09", compare=True)
    primary = document(
        trip.url,
        "SFO to JFK, 2/9",
        leg(1, "SFO", "JFK")
        + "\n[$173](https://www.kayak.com/flights/SFO-JFK/2027-02-09/details/sample)\n\n"
        "Prices are per person",
    )
    body = (
        "### Top flights\n\nPrices include required taxes + fees for 1 adult.\n\n"
        "Track prices departing 2027-02-09\n\n"
        "- 8:20 PM\n\n  8:20 PM on Tue, Feb 9\n\n   \u2013 6:15 AM\\+1\n\n"
        "  6:15 AM on Wed, Feb 10\n\n  Sample Air\n\n  6 hr 55 min\n\n"
        "  SFO\n\n  First airport\n\n  \u2013\n\n  JFK\n\n  Second airport\n\n"
        "  Nonstop\n\n  $173\n\n  DepartureTue, Feb 9"
    )
    second = document(trip.comparison_url, "Example | Google Flights", body)
    confirmed = render_lookup(trip, primary, second)
    assert "1 of 1 matching fares" in confirmed
    assert "Google includes required taxes and fees" in confirmed
    cents = second.model_copy(update={"markdown": body.replace("$173", "$173.00")})
    assert "1 of 1 matching fares" in render_lookup(trip, primary, cents)
    lower = primary.model_copy(update={"markdown": primary.markdown.replace("$173", "$168")})
    dropped = render_lookup(trip, lower, second)
    assert "Dropped 1" in dropped and "KAYAK 168, Google 173" in dropped
    assert "Sample Air" in dropped and "No independently matched fares" in dropped
    empty = render_lookup(trip, lower, second.model_copy(update={"markdown": "No results"}))
    assert "Dropped 1" in empty and "Google unavailable" in empty
    assert "includes required taxes" not in empty
    missing = second.model_copy(update={"markdown": body.replace("Sample Air", "Other Air")})
    assert "Google no matching schedule price" in render_lookup(trip, lower, missing)
    for old, new in (
        ("$173", "$180"),
        ("### Top flights", "### Top departing flights"),
        ("$173\n", "$173\n\n  round trip\n"),
        ("JFK", "LGA"),
        ("Nonstop", "1 stop"),
        ("Sample Air", "Example Air"),
        ("on Tue, Feb 9", "on Wed, Feb 10"),
        ("departing 2027-02-09", "departing 2026-02-09"),
    ):
        changed = second.model_copy(update={"markdown": body.replace(old, new)})
        assert "No independently matched fares" in render_lookup(trip, primary, changed)
    assert "No independently matched fares" in render_lookup(
        trip, primary, second.model_copy(update={"cached": True})
    )
