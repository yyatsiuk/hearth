from datetime import UTC, datetime

from hearth.engine.snapshot.model import Node
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from hearth.offers.availability.rail import rail_state


def train(number: str, day: str, price: int, passenger: str) -> dict[str, object]:
    return {
        "legs": [
            {
                "serviceName": number,
                "origin": {"uic": "7015400"},
                "destination": {"uic": "8727100"},
                "timing": {
                    "departureDate": day,
                    "arrivalDate": day,
                    "departureTime": "06:01",
                    "arrivalTime": "09:29",
                    "duration": 148,
                },
                "serviceType": {"code": "ES"},
                "classOfService": {"name": "Eurostar Standard"},
                "products": [
                    {"passengerAgeGroup": {"type": passenger}, "isFareAddOn": False, "price": price}
                ],
            }
        ],
        "prices": {
            "displayPrice": price,
            "total": price,
            "adult": price,
            "child": 0,
            "senior": 0,
            "youth": 0,
        },
    }


def button(number: str, price: int) -> Node:
    return Node(
        "button",
        {
            "data-testid": "search-results-outbound-tab",
            "aria-disabled": "false",
            "data-e2e": number + "-2027-02-12-06:01-09:29-tab-0-panel",
        },
        children=(
            Node(
                "span", {"data-testid": "search-results-outbound-journey-price"}, text=f"£{price}"
            ),
            Node("#text", text=" Eurostar Standard"),
        ),
    )


def test_only_same_date_train_class_price_and_one_adult_can_match() -> None:
    day = "2027-02-12"
    # The neighbour has the right date and class, but a different train and price.
    sample = [
        train("9080", day, 102, "AD"),
        train("9081", day, 40, "AD"),
        train("9082", "2027-02-13", 30, "AD"),
        train("9083", day, 20, "CH"),
    ]
    root = Node(
        "main",
        children=(button("9080", 102), button("9081", 102), button("9082", 30), button("9083", 20)),
    )
    payload = {"data": {"journeySearch": {"outbound": {"journeys": [{"fares": sample}]}}}}
    state = rail_state(root, payload)
    trip = Lookup(kind="train", origin="London", destination="Paris", start=day)
    doc = Document(
        url=trip.url,
        final_url=trip.url,
        links=(trip.url,),
        status="ok",
        markdown="London Paris",
        fetched_at=datetime(2026, 11, 23, tzinfo=UTC),
        meta={"travel_rail": state},
    )
    out = render_lookup(trip, doc)
    assert "GBP per adult" in out and "1 of 1" in out and "ES 9080" in out and "- 102" in out
    assert "- 40" not in out and "- 30" not in out and "- 20" not in out
    assert "ES 9080" not in render_lookup(trip.model_copy(update={"max_price": 100}), doc)
    other = Lookup(kind="train", origin="Paris", destination="London", start=day)
    assert "ES 9080" not in render_lookup(
        other, doc.model_copy(update={"final_url": other.url, "links": (other.url,)})
    )
