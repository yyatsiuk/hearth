import json
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.daemon.schemas import ScrapeRequest, SearchRequest
from hearth.engine.snapshot.model import Node, PageSnapshot, Rect
from hearth.models import Document, SearchResponse, SearchResult
from hearth.offers.availability import Lookup, direct_hotel, read_lookup, render_lookup
from hearth.offers.availability.hotel_prices import site_minder_state
from hearth.offers.availability.hotel_site import dated_engine, official_booking
from hearth.offers.availability.public_page import with_public_travel

_BOX = Rect(0, 0, 80, 24)
_STAMP = datetime(2026, 12, 1, tzinfo=UTC)


def stay(property_name: str) -> Lookup:
    return Lookup(
        kind="hotel",
        destination="Example City",
        property_name=property_name,
        start="2027-03-16",
        end="2027-03-18",
        adults=2,
        compare=True,
    )


def website(trip: Lookup, url: str, *links: str) -> Node:
    entity = {
        "@type": "Hotel",
        "url": url,
        "name": trip.property_name,
        "address": {"addressLocality": trip.destination},
    }
    return Node(
        "main",
        children=(
            Node("script", {"type": "application/ld+json"}, text=json.dumps({"@graph": [entity]})),
            *(Node("a", {"href": link}, text="Book now", rect=_BOX) for link in links),
        ),
    )


def text(s: str) -> Node:
    return Node("#text", text=s, rect=_BOX)


def select_card(visible_amount: str = "USD 400.75", **attrs: str) -> Node:
    label = "Select, Queen Room - Flex, Pay later, USD 400.75 for 2 nights, 2 guests"
    return Node(
        "section",
        {"class": "book-price"},
        rect=_BOX,
        children=(
            Node("button", {"aria-label": label, **attrs}, rect=_BOX),
            text(visible_amount),
            text("Cost for 2 nights, 2 guests"),
        ),
    )


def page(url: str, root: Node, **kwargs: str) -> Document:
    doc = Document(url=url, final_url=url, status="ok", fetched_at=_STAMP, **kwargs)
    return with_public_travel(
        doc,
        PageSnapshot(
            url=url,
            final_url=url,
            title=doc.title or "",
            http_status=200,
            root=root,
        ),
    )


@pytest.mark.parametrize(
    "name,engine",
    [
        ("Amber House", "https://rates.amberhouse.example/?hotel=123&chain=42"),
        ("Cedar Lodge", "https://direct-book.com/properties/cedar-courtyard"),
    ],
)
async def test_named_hotel_follows_the_publishers_booking_link(
    name: str, engine: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trip = stay(name)
    site = f"https://www.{name.lower().replace(' ', '')}.example/"
    dated = dated_engine(engine, trip)
    assert dated
    expected = parse_qs(urlsplit(dated).query)
    assert {"2027-03-16", "2027-03-18", "USD", "2"}.issubset(v[0] for v in expected.values())
    sites: list[str] = []
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(direct_hotel, "monotonic", iter((100.0, 104.0)).__next__)
    monkeypatch.setattr(direct_hotel.asyncio, "sleep", pause)

    class Reader:
        async def search(self, req: SearchRequest, /) -> SearchResponse:
            assert req.fresh and name in req.query and trip.destination in req.query
            return SearchResponse(
                query=req.query,
                results=(
                    SearchResult(title=name, url="https://reseller.example/rooms"),
                    SearchResult(title=name, url=site),
                ),
            )

        async def scrape(self, req: ScrapeRequest, /) -> Document:
            assert req.browser == "public" and req.options.fresh and req.options.fallback is False
            sites.append(req.url)
            if req.url == trip.url:
                return Document(url=req.url, final_url=req.url, status="error", fetched_at=_STAMP)
            if req.url == site:
                return page(site, website(trip, site, engine))
            assert req.url == dated
            if "hotel" in expected:
                card = dated + "&productcurrency=USD"
                block = (
                    f"### [Flex]({card})\n\n$201\n\nPer Night\n\n"
                    "Including all fees - Excluding Taxes\n"
                )
                return page(
                    dated,
                    Node("main"),
                    title=f"{name} - Reservations - Room Availability",
                    markdown=(
                        f"## Queen Room\n[Room Details]({card})\n{block}"
                        + block.replace("Flex", "Members").replace("$201", "$90")
                    ),
                )
            return page(
                dated,
                Node(
                    "main",
                    children=(
                        text("Tue, 16 Mar 27 \u2013 Thu, 18 Mar 27"),
                        text("1 room, 2 guests"),
                        select_card(),
                    ),
                ),
                title=f"{name} - Availability",
            )

    reader = Reader()
    pages = await read_lookup(reader, trip, "mcp")
    result = render_lookup(trip, *pages)
    assert sites == [trip.url, site, dated] and "Difference unavailable" in result
    assert "Direct · Queen Room · Flex" in result and "- 90" not in result
    if "hotel" in expected:
        assert pauses == [6.0]
        assert "- 201" in result and "USD per night" in result and "taxes excluded" in result
        rate = pages[-1]
        assert rate
        for bad in ("adult=1", "adult=2&currency=EUR", "adult=2&promo=MEMBER"):
            wrong = rate.model_copy(update={"markdown": rate.markdown.replace("adult=2", bad)})
            assert "- 201" not in render_lookup(trip, *pages[:-1], wrong)
    else:
        assert not pauses
        assert (
            "- 400.75" in result
            and "USD stay total" in result
            and "taxes/fees not stated" in result
        )
    sites.clear()
    await read_lookup(reader, trip.model_copy(update={"compare": False}), "mcp")
    assert sites == [trip.url]


def test_booking_link_requires_one_property_matching_the_city_and_publisher() -> None:
    trip = stay("Amber House")
    site = "https://www.amberhouse.example/"
    link = "https://rates.example/?hotel=824"
    for root, url in [
        (website(trip, site, link), "https://reseller.example/hotels/amberhouse"),
        (website(trip.model_copy(update={"destination": "Elsewhere"}), site, link), site),
        (website(stay("Amber House Annex"), site, link), site),
        (website(trip, site, link, link + "2"), site),
        (website(trip, site, link + "&promo=member"), site),
    ]:
        assert not official_booking(root, url, trip)
    root = website(trip, site, link)
    with_city = trip.model_copy(update={"property_name": "Amber House, Example City"})
    assert official_booking(root, site, with_city) == dated_engine(link, trip)
    hidden = replace(root.children[1], rect=None)
    assert not official_booking(replace(root, children=(root.children[0], hidden)), site, trip)


def test_select_button_needs_visible_matching_price_dates_and_party() -> None:
    trip = stay("Cedar Lodge")
    dates, party = "Tue, 16 Mar 27 \u2013 Thu, 18 Mar 27", "1 room, 2 guests"
    for d, p, card in [
        (dates, party, select_card("USD 99.50")),
        (dates, party, select_card(disabled="")),
        (dates.replace("18 Mar", "19 Mar"), party, select_card()),
        (dates, "2 rooms, 2 guests", select_card()),
    ]:
        assert not site_minder_state(Node("main", children=(text(d), text(p), card)), trip)
