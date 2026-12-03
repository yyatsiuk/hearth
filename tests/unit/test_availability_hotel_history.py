"""Compare the dated listing actually returned with the named card for the same property."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup, result
from hearth.offers.availability.hotel_history import RecentListings

_START = datetime(2026, 11, 24, 12, tzinfo=UTC)


def _trip() -> Lookup:
    return Lookup(
        kind="hotel",
        destination="Lisbon",
        start="2027-03-16",
        end="2027-03-18",
        adults=2,
        limit=1,
    )


def _page(trip: Lookup, markdown: str = "", **meta: str) -> Document:
    return Document(
        url=trip.url,
        final_url=trip.url,
        fetched_at=_START,
        status="ok",
        title=f"Search results: {trip.location_query}.",
        links=(trip.url,),
        markdown=markdown,
        meta=meta,
    )


def _card(trip: Lookup, name: str, slug: str, price: int) -> str:
    link = (
        f"https://www.booking.com/hotel/pt/{slug}.html?checkin={trip.start}&checkout={trip.end}"
        f"&group_adults={trip.adults}&group_children=0&no_rooms=1&matching_block_id=42"
    )
    return (
        f"### [{name} Opens in new window]({link})\n\n[LisbonShow on map]({link})\n\n"
        f"#### Twin\n\n2 nights, 2 adults\n\nPrice ${price}\n\n[See availability]({link})\n"
    )


def _named(trip: Lookup, slug: str, **changes: object) -> Document:
    key = f"/hotel/pt/{slug}.html|{trip.start}|{trip.end}|{trip.adults}|0|1|"
    fields = {
        "name": trip.property_name,
        "location": "Lisbon",
        "distance": "",
        "score": "",
        "count": "",
        "unavailable": True,
    }
    return _page(trip, travel_places=json.dumps({key: fields | changes}))


def test_only_a_shown_verified_listing_can_disagree_with_the_named_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(result, "_recent_listings", RecentListings())
    trip = _trip()
    named = trip.model_copy(update={"property_name": "Maple Inn", "compare": True})
    cheaper = trip.model_copy(update={"property_name": "Willow Inn"})
    listing = _page(
        trip,
        "## Property Type\n\n[x]\n\nHotels\n\n"
        + _card(trip, "Maple Inn", "maple", 121)
        + _card(trip, "Willow Inn", "willow", 100),
    )
    unavailable = _named(named, "maple")
    assert "unavailable" in render_lookup(named, unavailable)
    assert "disagree" not in render_lookup(named, unavailable)

    first = render_lookup(trip, listing)
    assert "Willow Inn" in first and "Maple Inn" not in first
    assert "disagree" not in render_lookup(named, unavailable)
    assert "disagree" in render_lookup(cheaper, _named(cheaper, "willow"))
    refundable = trip.model_copy(update={"limit": 2, "free_cancellation": True})
    assert "Maple Inn" not in render_lookup(refundable, _page(refundable, listing.markdown))
    assert "disagree" not in render_lookup(named, unavailable)
    bad = listing.model_copy(update={"cached": True})
    render_lookup(trip.model_copy(update={"limit": 2}), bad)
    assert "disagree" not in render_lookup(named, unavailable)

    assert "Maple Inn" in render_lookup(trip.model_copy(update={"limit": 2}), listing)
    answer = render_lookup(named, unavailable)
    assert "disagree" in answer and "uncertain" in answer and "Direct site unread" in answer
    assert "121" not in answer
    assert "disagree" not in render_lookup(named, _named(named, "other-property"))
    assert "disagree" not in render_lookup(named, _named(named, "maple", unavailable=False))
    renamed = named.model_copy(update={"property_name": "Maple House"})
    assert "disagree" not in render_lookup(renamed, _named(renamed, "maple"))
    for changed in (
        named.model_copy(update={"start": named.start + timedelta(days=1)}),
        named.model_copy(update={"adults": 1}),
    ):
        assert "disagree" not in render_lookup(changed, _named(changed, "maple"))

    elsewhere = named.model_copy(update={"destination": "Porto"})
    assert "disagree" not in render_lookup(elsewhere, _named(elsewhere, "maple", location="Porto"))
    qualified = named.model_copy(update={"destination": "Lisbon, Portugal"})
    assert "disagree" in render_lookup(qualified, _named(qualified, "maple"))
    for delta in (timedelta(seconds=-1), timedelta(days=1)):
        outside_window = unavailable.model_copy(update={"fetched_at": _START + delta})
        assert "disagree" not in render_lookup(named, outside_window)
