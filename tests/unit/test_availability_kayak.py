"""Synthetic KAYAK quotes with the same neighbours, redirects and duplicate prices as live cards."""

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from hearth.offers.availability.cars import car_state
from hearth.offers.availability.flight_state import flight_state
from hearth.offers.availability.public_page import with_public_travel
from hearth.offers.availability.query import same_search


def text(s: str) -> Node:
    return Node("#text", text=s)


def document(trip: Lookup, root: Node, markdown: str, key: str, state: str) -> Document:
    doc = Document(
        url=trip.url,
        final_url=trip.url,
        links=(trip.url,),
        title="SFO to JFK, 1/15",
        fetched_at=datetime(2026, 11, 23, tzinfo=UTC),
        markdown=markdown,
        meta={key: state},
        status="ok",
    )
    return with_public_travel(doc, PageSnapshot(trip.url, trip.url, root))


def flight_poll(path: str) -> dict[str, Any]:
    return {
        "status": "complete",
        "searchUrl": {"url": path},
        "searchStatus": {"passengerDetails": [{"type": "ADT"}]},
        "priceMode": "per-person",
        "results": [
            {
                "type": "core",
                "shareableId": "sample",
                "legs": [{"id": "out"}],
                "featuredBookingOptions": [{"winningBookingOptionIndex": 0}],
                "bookingOptions": [
                    {
                        "displayPrice": {"price": 150, "currency": "USD"},
                        "bookingUrl": {"url": "/book/flight?code=fiction"},
                        "fees": {"carryOnDisplay": "Included", "checkedBagDisplay": "Not included"},
                    }
                ],
            }
        ],
        "legs": {"out": {"duration": 330, "segments": [{"id": "a"}]}},
        "segments": {
            "a": {
                "origin": "SFO",
                "destination": "JFK",
                "departure": "2027-01-15T13:00",
                "arrival": "2027-01-15T21:30",
            }
        },
    }


def flight_card(link: str, price: int, rank: int) -> Node:
    leg = Node(
        "li",
        children=tuple(
            text(s) for s in ("1:00 pm \u2013 9:30 pm", "Test Air", "nonstop", "5h 30m", "SFO-JFK")
        ),
    )
    return Node(
        "article",
        {"aria-label": f"Result item {rank}"},
        children=(
            leg,
            Node("a", {"href": link}, children=(text(f"${price}"),)),
            text("Basic"),
            text("Select"),
        ),
    )


def test_flight_poll_binds_opaque_price_and_keeps_independently_dated_markdown_card() -> None:
    trip = Lookup(kind="flight", origin="SFO", destination="JFK", start="2027-01-15", sort="site")
    path = urlsplit(trip.url).path
    data = flight_poll(path)
    good = flight_card("/book/flight?code=fiction", 150, 2)
    root = Node("main", children=(flight_card("/book/flight?code=neighbour", 25, 1), good))
    dated = "https://www.kayak.com" + path + "/details/other?viewRank=1"
    md = (
        "Prices are per person\n\n1. 1:00 pm \u2013 9:30 pm\n\n   Other Air\n\n   nonstop\n\n"
        "   5h 30m\n\n   SFO\n\n   \\-\n\n   JFK\n\n"
        f"[$175]({dated})\n\nRegular\n\n[Select]({dated})"
    )

    def answer(payload: dict[str, Any], node: Node = root, markdown: str = "") -> str:
        projected = flight_state(node, payload, trip.url)
        assert "fiction" not in projected
        return render_lookup(trip, document(trip, node, markdown, "travel_flights", projected))

    out = answer(data, markdown=md)
    assert "2 of 2" in out and out.index("- 175") < out.index("- 150")
    assert "Basic" in out and "carry-on incl." in out and "checked bag extra" in out
    assert f"Offer page: {dated}" in out
    assert f"Search page: {trip.url}" in out
    assert "code=fiction" not in out
    assert "- 25" not in out
    assert "- 150" in answer(data)
    assert "- 150" not in answer(data | {"searchStatus": {"passengerDetails": [{"type": "CHD"}]}})
    assert "- 150" not in answer(data | {"searchUrl": {"url": path.replace("SFO", "LAX")}})
    assert "- 150" not in answer(data, flight_card("/book/flight?code=alien", 150, 2))
    assert "- 150" not in answer(data, flight_card("about:/book/flight?code=fiction", 150, 2))
    assert "- 100" not in answer(data, flight_card("/book/flight?code=fiction", 100, 2))
    wrong = data["segments"]["a"] | {"departure": "2027-01-16T13:00", "arrival": "2027-01-16T21:30"}
    assert "- 150" not in answer(data | {"segments": {"a": wrong}})
    assert "- 150" not in answer(
        data, flight_card(path.replace("01-15", "01-16") + "/details/sample", 150, 1)
    )


def test_only_completed_flight_page_can_ignore_an_unfinished_price_alert() -> None:
    trip = Lookup(
        kind="flight",
        origin="SFO",
        destination="JFK",
        start="2027-01-15",
        max_stops=0,
        max_price=180.10,
    )
    assert parse_qs(urlsplit(trip.url).query)["fs"] == ["stops=0;price=-181"]
    reordered = trip.url.replace("stops%3D0%3Bprice%3D-181", "price%3D-181%3Bstops%3D0")
    assert same_search(reordered, trip.url)
    assert not same_search(reordered.replace("181", "182"), trip.url)
    data = flight_poll(urlsplit(trip.url).path)
    card = flight_card("/book/flight?code=fiction", 150, 1)
    widget = Node("div", {"role": "region"}, children=(text("Loading"), text("Track prices")))
    ready = Node("div", {"id": "hiddenAlertContainer"}, text="Results ready.")

    def answer(nodes: tuple[Node, ...], status: str = "complete", md: str = "Loading") -> str:
        root = Node("main", children=(card, *nodes))
        state = flight_state(root, data | {"status": status}, trip.url)
        return render_lookup(trip, document(trip, root, md, "travel_flights", state))

    assert "- 150" in answer((widget, ready))
    for out in (
        answer((widget,)),
        answer((widget, ready, text("Loading"))),
        answer((widget, ready), "pending"),
        answer((widget, ready), md="Loading\n75% complete"),
        answer((Node("span", {"id": "hiddenAlertContainer"}, text="75% complete."),), md="Fares"),
    ):
        assert "- 150" not in out and "Partial page" in out


def car_poll(path: str) -> dict[str, Any]:
    provider = {
        "code": "dealer",
        "pickupLocationId": "desk",
        "currencyCode": "USD",
        "totalPrice": {"currency": "USD", "price": 78},
        "dayPrice": {"currency": "USD", "price": 26, "localizedPrice": "$26"},
        "isOpaque": False,
        "isInlineAdOption": False,
        "carRateType": "bestAvailable",
        "vehicleDetail": {
            "brand": "Sample Wagon",
            "localizedCarClassName": "Compact SUV",
            "adultCount": 5,
        },
        "knownFees": [{"feeType": "securityDeposit", "feeStatus": "notIncluded"}],
        "mileagePolicy": {"localizedTotalLimit": "Unlimited miles"},
    }
    return {
        "status": "complete",
        "priceMode": "total",
        "cachedResults": False,
        "displayCurrencyCode": "USD",
        "searchUrl": {"url": path},
        "providerMap": {"dealer": {"name": "Seller"}, "other": {"name": "Alternate"}},
        "agencyMap": {"agency": {"name": "Rental Co"}},
        "carLocationMap": {
            "desk": {"airportCode": "LAX", "isAirport": True, "locationType": "SHUTTLE"}
        },
        "combinedResults": [
            {
                "resultId": "correct",
                "agencyCode": "agency",
                "carTypeGroups": ["suv"],
                "isP2P": False,
                "isOpaque": False,
                "providers": [
                    provider,
                    provider | {"code": "other", "totalPrice": {"currency": "USD", "price": 48}},
                ],
            }
        ],
    }


def test_cars_bind_vehicle_price_supplier_party_and_both_times() -> None:
    trip = Lookup(
        kind="car",
        destination="LAX",
        start="2027-01-15",
        end="2027-01-18",
        pickup_hour=10,
        dropoff_hour=11,
        adults=4,
        car_class="suv",
    )
    assert "/2027-01-15-10h/2027-01-18-11h/SUV?" in trip.url
    path = "/cars/LAX-a123/2027-01-15-10h/2027-01-18-11h"
    data = car_poll(path)

    def card(key: str, seller: str, amount: int) -> Node:
        fields = (
            "Sample Wagon",
            "or similar Compact SUV",
            "Alternate",
            "$48",
            seller,
            f"${amount}",
            "Total",
        )
        return Node("article", {"data-result-id": key}, children=tuple(text(s) for s in fields))

    def answer(payload: dict[str, Any], node: Node, request: Lookup = trip) -> str:
        state = car_state(node, payload, request.url)
        return render_lookup(request, document(request, node, "", "travel_cars", state))

    good = card("correct", "Seller", 78)
    root = Node("main", children=(good, card("neighbour", "Seller", 45)))
    out = answer(data, root)
    assert "- 78" in out and "- 45" not in out and "- 48" not in out
    assert f"Search page: {trip.url}" in out
    assert "Rental Co via Seller" in out and "5 seats" in out and "security deposit excluded" in out
    other_terms = (*good.children[:4], text("includes taxes and fees"), *good.children[4:])
    assert "taxes/fees not stated" in answer(
        data, Node("article", good.attrs, children=other_terms)
    )
    primary_terms = (*good.children, text("includes taxes and fees"))
    assert "includes taxes and fees" in answer(
        data, Node("article", good.attrs, children=primary_terms)
    )
    assert "- 78" not in answer(data, root, trip.model_copy(update={"adults": 6}))
    assert "- 78" not in answer(data, root, trip.model_copy(update={"max_price": 77}))
    assert "- 78" not in answer(data, root, trip.model_copy(update={"dropoff_hour": 10}))
    assert "- 78" not in answer(data | {"cachedResults": True}, root)
    assert "- 78" not in answer(data | {"status": "pending"}, root)
    assert "- 78" not in answer(data, card("correct", "Alternate", 78))
    assert "- 48" not in answer(data, card("correct", "Seller", 48))

    # The selected seller's larger amount is now followed by a labelled daily price.
    def daily(s: str) -> Node:
        return Node(
            "article", good.attrs, children=(*good.children[:-1], text(s), text("View deal"))
        )

    assert "- 78" in answer(data, daily("$26 per day"))
    assert "- 78" not in answer(data, daily("$48 per day"))
    row = data["combinedResults"][0]
    assert "- 78" not in answer(data | {"combinedResults": [row | {"isAd": True}]}, root)
    assert "- 78" not in answer(
        data | {"combinedResults": [row | {"carTypeGroups": ["sedan"]}]}, root
    )
    assert "- 78" not in answer(
        data | {"carLocationMap": {"desk": {"airportCode": "SFO", "isAirport": True}}}, root
    )


def test_return_poll_keeps_each_leg_duration_layover_and_actual_departure_date() -> None:
    trip = Lookup(
        kind="flight", origin="SFO", destination="JFK", start="2027-01-15", end="2027-01-18"
    )
    data = flight_poll(urlsplit(trip.url).path)
    data["results"][0]["legs"].append({"id": "back"})
    data["legs"]["back"] = {
        "duration": 525,
        "segments": [{"id": "b", "layover": {"duration": 90}}, {"id": "c"}],
    }
    data["segments"].update(
        {
            "b": {
                "origin": "JFK",
                "destination": "DEN",
                "departure": "2027-01-18T09:00",
                "arrival": "2027-01-18T11:30",
            },
            "c": {
                "origin": "DEN",
                "destination": "SFO",
                "departure": "2027-01-18T13:00",
                "arrival": "2027-01-18T14:45",
            },
        }
    )
    out = flight_card("/book/flight?code=fiction", 150, 1)
    back = Node(
        "li",
        children=tuple(
            text(s)
            for s in (
                "9:00 am \u2013 2:45 pm",
                "West Air",
                "1 stop",
                "DEN 1h 30m",
                "8h 45m",
                "JFK-SFO",
            )
        ),
    )
    root = Node("article", out.attrs, children=(out.children[0], back, *out.children[1:]))

    def render(request: Lookup) -> str:
        state = flight_state(root, data, request.url)
        return render_lookup(request, document(request, root, "", "travel_flights", state))

    reply = render(trip)
    assert (
        "5h 30m nonstop Test Air / 9:00 am" in reply
        and "8h 45m 1 stop via DEN 1h 30m West Air" in reply
    )
    assert "- 150" not in render(trip.model_copy(update={"max_stops": 0}))
    data["segments"]["b"]["departure"] = "2027-01-17T09:00"
    assert "- 150" not in render(trip)
