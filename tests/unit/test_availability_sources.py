import json
from datetime import UTC, datetime

import pytest

import hearth.availability as availability
from hearth.availability import Lookup, read_lookup, render_lookup
from hearth.availability.airports import metro_state
from hearth.availability.calendar import calendar_months
from hearth.availability.public_page import with_public_travel
from hearth.daemon.schemas import ScrapeRequest
from hearth.engine.snapshot import Node, PageSnapshot, Rect
from hearth.models import Document
from tests.unit.test_client_start import loaded

_VISIBLE = Rect(0, 0, 80, 24)


def node(tag: str, text: str = "", **attrs: str) -> Node:
    return Node(tag, attrs, text=text, rect=_VISIBLE)


def google(trip: Lookup, *, price: int = 219, day: str = "Friday, January 15") -> Document:
    url = trip.comparison_url
    switch = "Track prices from X to Y departing 2027-01-15"
    if trip.end:
        switch += f" and returning {trip.end}"
    rt = " round trip total" if trip.end else ""
    label = (
        f"From 219 US dollars{rt}. Nonstop flight with Example Air. Leaves First Airport at "
        f"8:00 AM on {day} and arrives at Second Airport at 4:30 PM on Friday, January 15. "
        "Total duration 5 hr 30 min. Select flight"
    )
    card = Node(
        "li",
        rect=_VISIBLE,
        children=(
            node("div", role="link", **{"aria-label": label}),
            *(node("#text", s) for s in ("SFO", "\u2013", "JFK", f"${price}")),
        ),
    )
    root = Node(
        "main",
        children=(
            node("button", role="switch", **{"aria-label": switch}),
            card,
        ),
    )
    doc = Document(
        url=url,
        final_url=url,
        status="ok",
        title="X to Y | Google Flights",
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
        markdown=(
            "## Search results\n\n1 result returned.\n\n"
            "Prices include required taxes + fees for 1 adult."
        ),
    )
    return with_public_travel(
        doc, PageSnapshot(url=url, final_url=url, root=root, title=doc.title or "", http_status=200)
    )


async def test_cooling_primary_uses_a_fresh_second_card(monkeypatch: pytest.MonkeyPatch) -> None:

    monkeypatch.setattr(availability, "_cool_until", {})
    trip = Lookup(kind="flight", origin="SFO", destination="JFK", start="2027-01-15")

    class Reader:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def scrape(self, req: ScrapeRequest, /) -> Document:
            self.calls.append(req.url)
            assert req.browser == "public" and req.options.fresh and req.options.fallback is False
            if req.url == trip.url:
                return Document(
                    url=req.url,
                    final_url=req.url,
                    status="ok",
                    markdown="40% complete.",
                    fetched_at=datetime.now(UTC),
                )
            return google(trip)

    reader = Reader()
    for _ in range(2):
        primary, second = await read_lookup(reader, trip, "mcp")
        out = render_lookup(trip, primary, second)
        assert "- 219" in out and "Google Flights" in out
    assert reader.calls == [trip.url, trip.comparison_url, trip.comparison_url]


def test_google_requires_visible_card_amount_dates_route_and_trip_basis() -> None:
    trip = Lookup(
        kind="flight",
        origin="SFO",
        destination="JFK",
        start="2027-01-15",
        end="2027-01-23",
        compare=True,
    )
    doc = google(trip)
    assert "- 219" in render_lookup(trip, None, doc)
    assert "return leg" in render_lookup(trip, None, doc)
    for bad in (
        google(trip, price=49),
        google(trip, day="Saturday, January 16"),
        doc.model_copy(update={"cached": True}),
        doc.model_copy(update={"meta": doc.meta | {"travel_pending": "true"}}),
    ):
        assert "- 219" not in render_lookup(trip, None, bad)
    assert "- 219" not in render_lookup(trip.model_copy(update={"max_stops": 0}), None, doc)


def test_direct_hotel_excludes_member_rates_wrong_party_and_wrong_currency() -> None:
    trip = Lookup(
        kind="hotel",
        destination="San Francisco",
        start="2027-01-22",
        end="2027-01-24",
        property_name="Hotel Zephyr",
        adults=2,
        compare=True,
    )
    stamp = datetime(2026, 12, 1, tzinfo=UTC)
    ota = Document(url=trip.url, final_url=trip.url, status="error", fetched_at=stamp)
    url = trip.comparison_url
    card_url = url + "&child=0&productcurrency=USD"
    body = (
        f"## Sample King\n\n[Room Details]({card_url})\n\n"
        f"### [Best Flexible Rate]({card_url})\n\nBest Flexible Rate\n\n$201\n\n"
        "Per Night\n\nIncluding all fees - Excluding Taxes\n\n"
    )
    direct = Document(
        url=url,
        final_url=url,
        status="ok",
        fetched_at=stamp,
        title="Hotel Zephyr - Fisherman's Wharf - Reservations - Room Availability",
        markdown=body + body.replace("Best Flexible Rate", "Member rate").replace("201", "99"),
    )
    output = render_lookup(trip, ota, direct)
    assert "- 201" in output and "- 99" not in output and "taxes excluded" in output
    for bad in ("adult=1", "adult=2&currency=EUR", "adult=2&promo=MEMBER"):
        assert "- 201" not in render_lookup(
            trip, ota, direct.model_copy(update={"markdown": body.replace("adult=2", bad)})
        )
    assert "- 201" not in render_lookup(trip.model_copy(update={"breakfast": True}), ota, direct)


def test_availability_import_stays_light() -> None:
    assert loaded("hearth.availability") == set()


def test_metro_membership_comes_from_both_dated_endpoints() -> None:
    def location(code: str, *members: str) -> dict[str, object]:
        info: dict[str, object] = {"airportCode": code}
        if members:
            info["metroForCodes"] = members
        return {"locations": [info], "isNearby": False}

    origin, city = location("SFO"), location("ABC", "AAA", "BBB")
    legs = [
        {"origin": origin, "destination": city, "date": "2027-01-15"},
        {"origin": city, "destination": origin, "date": "2027-01-20"},
    ]
    url = "https://www.kayak.com/flights/SFO-ABC/2027-01-15/2027-01-20"

    def projected(legs: list[dict[str, object]]) -> dict[str, str]:
        body = json.dumps({"serverData": {"FlightSearchStatus": {"legs": legs}}})
        return metro_state(
            Node(
                "script",
                {"id": "jsonData_R9DataStorage", "type": "application/json"},
                children=(Node("#text", text=body),),
            ),
            url,
        )

    assert projected(legs)["travel_airports_ABC"] == "AAA BBB"
    for wrong in (
        {"date": "2027-01-21"},
        {"origin": location("ABC", "BBB", "CCC")},
        {"origin": city | {"isNearby": True}},
    ):
        assert not projected([legs[0], legs[1] | wrong])


def test_carrier_calendar_checks_date_currency_availability_and_month_extrema() -> None:
    trip = Lookup(
        kind="calendar", origin="DUB", destination="STN", start="2027-03-01", end="2027-03-03"
    )
    url = trip.comparison_url
    stamp = datetime(2026, 12, 1, tzinfo=UTC)

    def fare(day: str, value: int) -> dict[str, object]:
        return {
            "day": day,
            "departureDate": day + "T09:00:00",
            "arrivalDate": day + "T10:30:00",
            "soldOut": False,
            "unavailable": False,
            "price": {
                "value": value,
                "valueMainUnit": str(value),
                "valueFractionalUnit": "00",
                "currencyCode": "USD",
                "currencySymbol": "$",
            },
        }

    low, high = fare("2027-03-01", 29), fare("2027-03-03", 62)
    mid = fare("2027-03-02", 29)
    primary = Document(url=trip.url, final_url=trip.url, status="ok", fetched_at=stamp)

    def reply(row: dict[str, object], *, altered: bool = False, final: str = url) -> str:
        source = {"fares": [low, row, high], "minFare": high if altered else low, "maxFare": high}
        page = Document(
            url=url,
            final_url=final,
            status="ok",
            content_type="json",
            fetched_at=stamp,
            markdown=json.dumps({"outbound": source}),
        )
        return render_lookup(trip, primary, page)

    assert "lowest 29.00 on 2027-03-01, 2027-03-02" in reply(mid)
    for bad in (
        mid | {"unavailable": True},
        mid | {"soldOut": True},
        mid | {"departureDate": "2027-03-03T09:00:00"},
        mid | {"price": {"currencyCode": "EUR", "value": 1}},
    ):
        assert "02=?" in reply(bad) and "No minimum confirmed." in reply(bad)
    assert "No confirmed daily fares" in reply(mid, altered=True)
    assert "No confirmed daily fares" in reply(mid, final=url.replace("/STN/", "/LTN/"))


async def test_cross_month_calendar_reads_both_dated_pages_in_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trip = Lookup(
        kind="calendar", origin="SFO", destination="SEA", start="2027-01-31", end="2027-02-01"
    )
    requested: list[str] = []
    pauses: list[float] = []

    async def clock_sleep(delay: float) -> None:
        pauses.append(delay)

    monkeypatch.setattr(availability.asyncio, "sleep", clock_sleep)

    class Reader:
        async def scrape(self, req: ScrapeRequest, /) -> Document:
            requested.append(req.url)
            dates = {"2027-01-31": "98"} if len(requested) == 1 else {"2027-02-01": "85"}
            return Document(
                url=req.url,
                final_url=req.url,
                links=(req.url,),
                status="ok",
                fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
                markdown="SFO\nSEA\nPrices are quoted per person in US dollars for one way",
                meta={"travel_calendar": json.dumps(dates)},
            )

    pages = await read_lookup(Reader(), trip, "mcp")
    assert len(requested) == 2 and "OD=2027-02-01" in requested[1] and 9 < pauses[0] <= 10
    assert "lowest 85 on 2027-02-01" in render_lookup(trip, *pages)


def test_31_days_can_span_three_monthly_sources() -> None:
    trip = Lookup(
        kind="calendar", origin="DUB", destination="STN", start="2027-01-31", end="2027-03-02"
    )
    assert [(str(q.start), str(q.end)) for q in calendar_months(trip)] == [
        ("2027-01-31", "2027-01-31"),
        ("2027-02-01", "2027-02-28"),
        ("2027-03-01", "2027-03-02"),
    ]
