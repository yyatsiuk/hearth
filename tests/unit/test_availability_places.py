from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from hearth.engine.snapshot.model import Node
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from hearth.offers.availability.stays import booking_title
from tests.unit.test_availability_state import listing, read


def trip(kind: str, destination: str, **options: object) -> Lookup:
    return Lookup.model_validate(
        {"kind": kind, "destination": destination, "start": "2027-01-15", "end": "2027-01-17"}
        | options
    )


def test_country_qualified_city_keeps_matching_cancelable_rooms_only() -> None:
    req = trip("hotel", "Lisbon, Portugal", adults=2, free_cancellation=True)
    body = "## Property Type\n\n[x]\n\nHotels\n\n"
    for name, country, city, rate in (
        ("Local House", "pt", "Lisbon", 199),
        ("Another Lisbon", "us", "Lisbon", 101),
        ("Outside City", "pt", "Sintra", 100),
    ):
        url = (
            f"https://www.booking.com/hotel/{country}/house-{rate}.html?checkin=2027-01-15"
            "&checkout=2027-01-17&group_adults=2&group_children=0&no_rooms=1"
        )
        body += (
            f"### [{name} Opens in new window]({url})\n\n[{city}Show on map]({url})\n\n"
            "#### Twin Room\n\n- Free cancellation\n\n2 nights, 2 adults\n\n"
            f"Price ${rate}.\n\n[See availability]({url})\n\n"
        )
    doc = Document(
        url=req.url,
        final_url=req.url,
        links=(req.url,),
        status="ok",
        title="Booking.com: Search results: Lisbon. Book your hotel now!",
        markdown=body,
        fetched_at=datetime(2026, 11, 24, tzinfo=UTC),
    )
    answer = render_lookup(req, doc)
    assert "Local House" in answer and "199" in answer
    assert "Another Lisbon" not in answer and "Outside City" not in answer


@pytest.mark.parametrize(
    "name",
    [
        "Honolulu International Airport (HNL)",
        "Honolulu International Airport",
        "Daniel K. Inouye International Airport",
        "Honolulu, HI",
        "HNL, HI",
    ],
)
def test_airport_words_and_city_state_reach_the_same_car_desk(name: str) -> None:
    req = trip("car", name)
    assert not req.unsupported
    assert req.url == trip("car", "HNL").url


@pytest.mark.parametrize("kind", ["flight", "calendar"])
def test_words_at_both_route_endpoints(kind: str) -> None:
    req = trip(kind, "Heathrow Airport", origin="San Francisco, CA")
    assert req.url == trip(kind, "LHR", origin="SFO").url
    assert req.comparison_url == trip(kind, "LHR", origin="SFO").comparison_url


def test_qualified_stations_remain_the_single_supported_train_route() -> None:
    req = trip("train", "Paris, France", origin="London, UK", end=None)
    assert req.url == trip("train", "Paris", origin="London", end=None).url
    other = trip("train", "Seattle, WA", origin="Emeryville, CA", end=None).unsupported
    assert "Seattle" in other and "scrape" in other and "\n" not in other


def test_unresolved_or_conflicting_airport_input_is_actionable() -> None:
    for name in (
        "Honolulu International Airport (SFO)",
        "Honolulu Airport (SFO), CA",
        "Fictitious Airfield",
        "Lisbon, Ohio",
        "New York, NJ",
        "Washington, VA",
    ):
        with pytest.raises(ValueError, match="destination") as err:
            trip("flight", name, origin="JFK")
        assert name in str(err.value) and "HNL" in str(err.value)


def test_hotel_compare_missing_property_names_only_the_missing_argument() -> None:
    with pytest.raises(ValidationError) as exc:
        trip("hotel", "Lisbon, Portugal", compare=True)
    msg = exc.value.errors()[0]["msg"]
    assert "property" in msg and "checkout" not in msg and "destination" not in msg


@pytest.mark.parametrize(
    "requested,region,card_city,accepted",
    [
        ("Honolulu, HI", "Hawaii", "Honolulu", True),
        ("Honolulu, ME", "Hawaii", "Honolulu", False),
        ("Honolulu International Airport (HNL)", "Hawaii", "Honolulu", True),
        ("Lisbon, Portugal", "Portugal", "Lisbon", True),
        ("Lisbon, Portugal", "United States", "Lisbon", False),
        ("Portland, OR", "Oregon", "Portland, Maine", False),
        ("PWM", "Oregon", "Portland", False),
        ("PDX", "Maine", "Portland", False),
        ("PWM", "Maine", "Portland", True),
    ],
)
def test_vacation_home_region_agrees_with_requested_city_and_card(
    requested: str, region: str, card_city: str, accepted: bool
) -> None:
    req = trip("rental", requested, end="2027-01-18")
    title = f"Airbnb | {req.stay_place.city} - Vacation Rentals & Places to Stay - {region}"
    card = listing(
        "Garden Home",
        card_city,
        "$450 for 3 nights",
        "/rooms/123?adults=1&check_in=2027-01-15&check_out=2027-01-18",
    )
    answer = read(req, title, "", Node("main", children=(card,)))
    assert ("Garden Home" in answer) == accepted
    if accepted and req.stay_place.airport:
        assert f"stays in {req.stay_place.city}" in answer


def test_city_served_by_named_airport_and_state_distinction() -> None:
    assert trip("flight", "New York City", origin="London, United Kingdom").origin == "LON"
    assert (
        trip("flight", "Washington DC", origin="Incheon Airport, South Korea").destination == "WAS"
    )
    assert trip("flight", "New York City", origin="London, UK").destination == "NYC"
    assert trip("hotel", "PWM").location_query == "Portland, ME"
    assert trip("hotel", "PDX").location_query == "Portland, OR"
    assert trip("hotel", "EWR").location_query == "New York, NY"
    assert trip("car", "Portland, OR").destination == "PDX"
    assert trip("car", "Portland, ME").destination == "PWM"
    assert trip("hotel", "Daniel K. Inouye International Airport").location_query == "Honolulu, HI"
    assert (
        trip("train", "Charles de Gaulle Airport", origin="Heathrow Airport", end=None).url
        == trip("train", "Paris", origin="London", end=None).url
    )


@pytest.mark.parametrize(
    "city", ["Newark, NJ", "Luton", "Orly", "Fiumicino", "International Falls, MN"]
)
def test_lodging_keeps_a_municipality_that_also_names_an_airport(city: str) -> None:
    req = trip("hotel", city)
    assert req.location_query == city
    assert req.stay_place.city == city.split(",", maxsplit=1)[0]
    assert req.stay_place.state == {"Newark, NJ": "nj", "International Falls, MN": "mn"}.get(
        city, ""
    )


@pytest.mark.parametrize(
    "place,name,title",
    [
        ("St. Louis, MO", None, "St. Louis"),
        ("Lisbon, Portugal", "St. Joseph Hotel", "St. Joseph Hotel Lisbon"),
        ("Lisbon, Portugal", "Maple Inn", "Maple Inn Lisbon, Portugal"),
    ],
)
def test_booking_title_preserves_periods_and_accepts_city_suffix(
    place: str, name: str | None, title: str
) -> None:
    req = trip("hotel", place, property_name=name)
    assert booking_title(req, f"Booking.com: Search results: {title}. Book your hotel now!")
    assert not booking_title(req, "Booking.com: Search results: St. Book your hotel now!")
