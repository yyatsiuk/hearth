"""The noon poll omits its hours. A date and time control must establish each missing hour."""

from decimal import Decimal

import pytest

from hearth.engine.snapshot.model import Node
from hearth.offers.availability import Lookup
from hearth.offers.availability.cars import CarPage, car_selection, car_state
from tests.unit.test_availability_kayak import car_poll, text

_NOON = "/cars/LAX/2027-01-15-12h/2027-01-18-12h"
_URL = "https://www.kayak.com" + _NOON
_BARE = "/cars/LAX-a123/2027-01-15/2027-01-18"


def controls(label: str, day: str, hour: str) -> Node:
    return Node(
        "div",
        children=(
            Node(
                "div",
                {"role": "button", "aria-label": day, "tabindex": "0"},
                children=(text(label), text(day)),
            ),
            Node(
                "div",
                {"role": "button", "aria-label": hour, "tabindex": "0"},
                children=(text(hour),),
            ),
        ),
    )


def card(*words: str, image: str = "") -> Node:
    return Node(
        "article",
        {"data-result-id": "correct"},
        children=(*[text(s) for s in words], Node("img", {"alt": image})),
    )


def test_bare_poll_date_means_noon_only_with_the_two_matching_search_controls() -> None:
    payload = car_poll(_BARE)
    vehicle = card("Sample Wagon", "or similar Compact SUV", "Seller", "$78", "Total")
    pickup = controls("Pick-up", "Jan 15", "Noon")
    dropoff = controls("Drop-off", "Jan 18", "Noon")

    def read(pick: Node, drop: Node, role: str = "search", url: str = _URL) -> str:
        root = Node("main", children=(Node("div", {"role": role}, children=(pick, drop)), vehicle))
        return car_state(root, payload, url)

    assert CarPage.model_validate_json(read(pickup, dropoff)).cars[0].total == 78
    assert not read(pickup, controls("Drop-off", "Jan 18", "10:00 am"))
    assert not read(pickup, controls("Drop-off", "Jan 19", "Noon"))
    assert not read(pickup, pickup)
    assert not read(pickup, dropoff, role="region")
    assert not read(pickup, dropoff, url=_URL.replace("12h", "10h"))


def test_book_action_and_class_only_card_still_require_the_matching_vehicle_and_price() -> None:
    payload = car_poll(_NOON)
    base = ("Sample Wagon", "or similar Compact SUV", "Seller", "$78")
    assert (
        CarPage.model_validate_json(car_state(card(*base, "$26 per day", "Book"), payload, _URL))
        .cars[0]
        .seller
        == "Seller"
    )
    assert not car_state(card(*base, "$25 per day", "Book"), payload, _URL)
    assert not car_state(card(*base, "$26 per day", "Unrelated"), payload, _URL)
    vehicle = payload["combinedResults"][0]["providers"][0]["vehicleDetail"]
    vehicle.update(brand="Class Mini Car", localizedCarClassName="Mini")
    terms = ("Mini", "View deal for more details.", "Seller", "$78", "Total")
    read = car_state(
        card(*terms, image="Vehicle type: Mini - Class Mini Car or similar"), payload, _URL
    )
    assert CarPage.model_validate_json(read).cars[0].category == "Mini"
    assert not car_state(
        card(*terms, image="Vehicle type: Mini - Other Car or similar"), payload, _URL
    )


@pytest.mark.parametrize(
    ("wanted", "category"),
    [
        ("economy", "Economy"),
        ("compact", "Compact"),
        ("midsize", "Intermediate"),
        ("intermediate", "Intermediate"),
        ("full-size", "Full-size"),
        ("suv", "Intermediate SUV"),
        ("minivan", "Minivan"),
    ],
)
def test_filter_matches_exact_class_and_preserves_source_company_and_tax(
    wanted: str, category: str
) -> None:
    trip = Lookup(
        kind="car", destination="LAX", start="2027-01-15", end="2027-01-18", car_class=wanted
    )

    data = car_poll(_NOON)
    provider = data["combinedResults"][0]["providers"][0]
    provider["vehicleDetail"]["localizedCarClassName"] = category
    node = card(
        "Sample Wagon",
        "or similar " + category,
        "Seller",
        "$78",
        "Total",
        "includes taxes and fees",
    )
    state = car_state(node, data, trip.url)
    rows, why = car_selection(state, trip.url, 1, trip.car_class, None, "")
    assert rows and not why and f"({category})" in rows[0].details
    assert "Rental Co via Seller" in rows[0].details and rows[0].tax == "includes taxes and fees"
    if category == "Intermediate SUV":
        assert not car_selection(state, trip.url, 1, "midsize", None, "")[0]
    for adults, price, key in ((7, None, "seat"), (1, Decimal(77), "price")):
        empty, reason = car_selection(state, trip.url, adults, trip.car_class, price, "")
        assert not empty and "1" in reason and key in reason.lower()


def test_empty_read_distinguishes_reported_stock_and_a_missing_verified_quote() -> None:

    def reason(md: str) -> str:
        rows, why = car_selection("", _URL, 1, None, None, md)
        assert not rows
        return why

    assert "257" in reason("Our work here is done. 257 cars found.")
    assert "0 cars" in reason("Our work here is done. 0 cars found.")
    assert "0 cars" not in reason("Results ready.")


def test_only_the_opaque_booking_company_is_known() -> None:
    payload = car_poll(_NOON)
    row = payload["combinedResults"][0]
    row["isOpaque"] = True
    for provider in row["providers"]:
        provider["isOpaque"] = True
        provider["vehicleDetail"]["localizedCarClassName"] = "Intermediate"
    node = card("Sample Wagon", "or similar Intermediate", "Seller", "$78", "Total")
    state = car_state(node, payload, _URL)
    rows, why = car_selection(state, _URL, 1, "midsize", None, "")
    assert not rows and "without naming the rental company" in why
    assert "78" not in state and "Seller" not in state


def test_desk_hours_reason_requires_a_source_statement_about_the_selected_times() -> None:
    zero = "Our work here is done. 0 cars found."
    closed = (
        "No cars are available because the rental desk is closed at your selected pick-up time."
    )
    assert "pick-up time" in car_selection("", _URL, 1, None, None, zero + "\n\n" + closed)[1]
    assert "closed" not in car_selection("", _URL, 1, None, None, zero + "\n\nOffice hours: 8-5")[1]
    assert (
        "closed"
        not in car_selection(
            "", _URL, 1, None, None, closed + "\n\nOur work here is done. 257 cars found."
        )[1]
    )


def test_vehicle_category_can_span_formatted_children_without_matching_a_partial_class() -> None:
    payload = car_poll(_NOON)
    node = card("Sample Wagon", "Seller", "$78", "Total")
    label = Node(
        "div", children=(text("or "), Node("b", children=(text("similar Comp"),)), text("act SUV"))
    )
    node = Node("article", node.attrs, children=(node.children[0], label, *node.children[1:]))
    assert CarPage.model_validate_json(car_state(node, payload, _URL)).cars[0].suv
    payload["combinedResults"][0]["providers"][0]["vehicleDetail"]["localizedCarClassName"] = (
        "Compact"
    )
    assert not car_state(node, payload, _URL)
