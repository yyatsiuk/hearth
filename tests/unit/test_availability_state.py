"""Synthetic public travel shapes. Each test contains an attractive but ineligible price."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlencode

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from hearth.offers.availability.diagnosis import select
from hearth.offers.availability.public_page import with_public_travel


def read(trip: Lookup, title: str, body: str, root: Node) -> str:
    snapshot = PageSnapshot(trip.url, trip.url, root, title=title)
    doc = Document(
        url=trip.url,
        final_url=trip.url,
        status="ok",
        fetched_at=datetime(2026, 11, 23, tzinfo=UTC),
        title=title,
        markdown=body,
        links=(trip.url,),
    )
    return render_lookup(trip, with_public_travel(doc, snapshot))


def text(value: str) -> Node:
    return Node("#text", text=value)


def test_grid_needs_every_date_and_the_calendar_navigation_must_match() -> None:
    trip = Lookup(
        kind="calendar", origin="SFO", destination="SEA", start="2027-01-11", end="2027-01-13"
    )

    def day(label: str) -> Node:
        return Node("button", {"role": "gridcell", "aria-label": label})

    nav = Node(
        "a",
        {
            "aria-label": "Next month",
            "href": trip.url + "&FareType=Lowest+price+available&CM=2027-02",
        },
    )
    buttons = (
        day("Selected, Monday, Jan 11, 2027. Fare: $110"),
        day("Tuesday, Jan 12, 2027. Fare: $89"),
        day("Wednesday, Jan 13, 2027. Fare: $89"),
        day("Thursday, Jan 14, 2027. Fare: $49"),
    )
    grid = Node("div", {"data-testid": "loaded-calendar", "role": "grid"}, children=buttons)

    def check(nav: Node, grid: Node) -> str:
        return read(
            trip,
            "Select Flights | Alaska Airlines",
            "SFO\n\nSEA\n\nPrices are quoted per person in US dollars for one way",
            Node("main", children=(nav, grid)),
        )

    assert "lowest 89 on 2027-01-12, 2027-01-13" in check(nav, grid)
    assert "No minimum confirmed" in check(nav, replace(grid, children=buttons[1:]))
    alien = replace(nav, attrs={**nav.attrs, "href": nav.attrs["href"].replace("O=SFO", "O=LAX")})
    assert "lowest 89" not in check(alien, grid)
    assert "lowest 89" not in check(replace(nav, attrs=nav.attrs | {"href": "http://["}), grid)


def listing(name: str, city: str, label: str, link: str) -> Node:
    def field(key: str, *parts: str) -> Node:
        return Node("div", {"data-testid": key}, children=tuple(text(p) for p in parts))

    return Node(
        "div",
        {"itemtype": "http://schema.org/ListItem"},
        children=(
            Node("meta", {"itemprop": "name", "content": name}),
            Node("meta", {"itemprop": "url", "content": link}),
            Node("a", {"href": link + "&search_id=sample"}),
            field("listing-card-title", "Cabin in " + city),
            field("listing-card-name", name),
            field("listing-card-subtitle", "2 bedrooms", "2 bedrooms", "3 beds"),
            field("price-availability-row", "for 3 nights", label, "Free cancellation"),
        ),
    )


def test_rental_keeps_only_the_same_dated_listing_and_current_total() -> None:
    trip = Lookup(
        kind="rental",
        destination="Tahoe",
        start="2027-01-29",
        end="2027-02-01",
        adults=4,
        max_price=400,
    )
    link = "/rooms/123?adults=4&check_in=2027-01-29&check_out=2027-02-01"
    cards = (
        listing("Pine", "Tahoe", "$894 for 3 nights, originally $1,200", link),
        listing("Wrong date", "Tahoe", "$1 for 3 nights", link.replace("01-29", "01-28")),
        listing("Wrong place", "Kingston", "$2 for 3 nights", link),
        listing("Wrong guests", "Tahoe", "$3 for 3 nights", link.replace("adults=4", "adults=2")),
        listing("Cap", "Tahoe", "$1,201 for 3 nights", link),
        listing("No explicit total", "Tahoe", "$80 per night", link),
    )
    root = Node("main", children=cards)
    answer = read(trip, "Airbnb | Tahoe - Rentals", "Prices include all fees", root)
    assert (
        "1 of 1" in answer and "- 894" in answer and "298.00/night" in answer and "Pine" in answer
    )
    assert "Wrong" not in answer and "1,200" not in answer and "/rooms/123" in answer
    assert "Airbnb search quote for 3 nights" in answer
    assert "fees included" in answer and "cleaning and service fees not itemized" in answer
    assert "taxes not stated" in answer
    line = cards[0].children[-1]
    with_fee = replace(line, children=(*line.children, text("Cleaning fee: $25")))
    itemized = replace(cards[0], children=(*cards[0].children[:-1], with_fee))
    terms = read(trip, "Airbnb | Tahoe - Rentals", "", Node("main", children=(itemized,)))
    assert "Cleaning fee: $25 · service fee not itemized" in terms
    assert "fee inclusion not stated" in terms and "fees included" not in terms
    assert "2 bedrooms, 3 beds" in answer
    neighbour_price = replace(cards[2], children=(cards[2].children[-1],))
    nested = replace(cards[0], children=(*cards[0].children[:-1], neighbour_price))
    assert "Pine" not in read(
        trip, "Airbnb | Tahoe - Rentals", "", Node("main", children=(nested,))
    )
    hotel = replace(cards[0].children[3], children=(text("Hotel in Tahoe"),))
    hotel_card = replace(cards[0], children=(*cards[0].children[:3], hotel, *cards[0].children[4:]))
    assert "Pine" not in read(trip, "Airbnb | Tahoe - Rentals", "", hotel_card)
    different_anchor = replace(
        cards[0].children[2], attrs={"href": link.replace("adults=4", "adults=3")}
    )
    mismatch = replace(
        cards[0], children=(*cards[0].children[:2], different_anchor, *cards[0].children[3:])
    )
    assert "- 894" not in read(trip, "Airbnb | Tahoe - Rentals", "", mismatch)
    different_party = replace(cards[0].children[2], attrs={"href": link + "&children=2"})
    mismatch = replace(
        cards[0], children=(*cards[0].children[:2], different_party, *cards[0].children[3:])
    )
    assert "- 894" not in read(trip, "Airbnb | Tahoe - Rentals", "", mismatch)
    ny = trip.model_copy(update={"destination": "New York"})
    city_cards = Node(
        "main",
        children=(
            listing("In town", "New York City", "$500 for 3 nights", link),
            listing("Outside", "West New York", "$400 for 3 nights", link),
        ),
    )
    result = read(ny, "Airbnb | New York City - Rentals", "", city_cards)
    assert "- 500" in result and "Outside" not in result


def room_json() -> dict[str, object]:
    return {
        "basicPropertyData": {"pageName": "sample", "location": {"countryCode": "pt"}},
        "displayName": {"text": "Sample Inn"},
        "location": {"displayLocation": "Lisbon", "mainDistance": "0.2 miles from Park"},
        "matchingUnitConfigurations": {"unitConfigurations": [{"name": "Twin", "unitId": 42}]},
        "blocks": [
            {
                "blockId": {
                    "roomId": "42",
                    "policyGroupId": "3",
                    "occupancy": 2,
                    "mealPlanId": 1,
                    "packageId": "0",
                    "bundleId": 0,
                },
                "freeCancellationUntil": "2027-01-20T00:00:00Z",
                "mealPlanIncluded": {"text": "Breakfast included"},
            }
        ],
        "soldOutInfo": {"isSoldOut": False},
        "priceDisplayInfoIrene": {
            "displayPrice": {
                "amountPerStay": {"amount": "$200.10", "amountRounded": "$200", "currency": "USD"}
            },
            "excludedCharges": {
                "excludeChargesList": [
                    {
                        "chargeInclusion": "EXCLUDED",
                        "amountPerStay": {"amount": "$10.30", "currency": "USD"},
                    },
                    {
                        "chargeInclusion": "INCLUDED",
                        "amountPerStay": {"amount": "$5.00", "currency": "USD"},
                    },
                ]
            },
        },
    }


def test_room_json_binds_to_rendered_room_price_dates_and_location() -> None:
    trip = Lookup(
        kind="hotel",
        destination="Park, Lisbon",
        property_name="Sample Inn",
        start="2027-01-29",
        end="2027-01-31",
        adults=2,
        free_cancellation=True,
        min_rating=8,
        breakfast=True,
        distance_m=805,
        max_price=110,
    )
    query = {
        "searchMeta": {
            "dates": {"checkin": "2027-01-29", "checkout": "2027-01-31"},
            "nbAdults": 2,
            "nbRooms": 1,
            "nbChildren": 0,
        },
        "destinationLocation": {"name": {"text": "Park"}},
        "appliedFilterOptions": [],
        "results": [room_json()],
    }
    url = "https://www.booking.com/hotel/pt/sample.html?" + urlencode(
        {
            "checkin": trip.start,
            "checkout": trip.end,
            "group_adults": 2,
            "group_children": 0,
            "no_rooms": 1,
            "matching_block_id": "42_3_2_1_0",
        }
    )
    markdown = (
        "## Property Type\n\n[x]\n\nHotels\n\n"
        f"### [Sample Inn Opens in new window]({url})\n\n[LisbonShow on map]({url})\n\n"
        f"[Scored 8.7\n\n8.7\n\nExcellent\n\n43 reviews]({url})\n\n"
        "#### Twin\n\n- **Free cancellation**\n\n"
        f"2 nights, 2 adults\n\nPrice $200\n\n[See availability]({url})"
    )

    def answer(q: dict[str, object], md: str = markdown, request: Lookup = trip) -> str:
        root = Node(
            "script",
            {"data-capla-store-data": "apollo"},
            children=(text(json.dumps({"ROOT_QUERY": {"searchQueries": {"search(input)": q}}})),),
        )
        return read(request, f"Search results: {request.location_query}.", md, root)

    result = answer(query)
    assert "- 210.40" in result and "105.20/night" in result and "8.7/10 (43)" in result
    assert (
        "200.10 quote + 10.30 charges" in result
        and "5.00 already included" in result
        and "0.2 miles from Park" in result
    )
    assert "free cancellation until 2027-01-20" in result and "breakfast included" in result
    assert "- 210" not in answer(query, markdown.replace("Price $200", "Price $199"))
    assert "- 210" not in answer(query, markdown.replace("#### Twin", "#### King"))
    assert "- 210" not in answer(query, markdown.replace("**Free cancellation**", "Non-refundable"))
    assert "- 210" not in answer(query, request=trip.model_copy(update={"min_rating": 9}))
    assert "- 210" not in answer(query, request=trip.model_copy(update={"max_price": 103}))
    assert "- 210" not in answer(query, request=trip.model_copy(update={"distance_m": 100}))
    assert "- 210" not in answer(
        query, request=trip.model_copy(update={"property_name": "Other Inn"})
    )
    no_meal = deepcopy(room_json())
    blocks = no_meal["blocks"]
    assert isinstance(blocks, list)
    blocks[0]["mealPlanIncluded"] = {"text": "Breakfast costs extra"}
    assert "- 210" not in answer(query | {"results": [no_meal]})
    other = room_json() | {"displayName": {"text": "Other Inn"}}
    assert "- 210" not in answer(query | {"results": [other]})

    # The source card and store still identify the quote if Markdown loses the room listing.
    def field(key: str, value: str = "", **attrs: str) -> Node:
        return Node("div", {"data-testid": key, **attrs}, text=value)

    card = Node(
        "article",
        {"data-testid": "property-card"},
        children=(
            field("title-link", href=url),
            field("title", "Sample Inn"),
            field("address-link", "Lisbon"),
            field("distance", "0.2 miles from Park"),
            field("review-score", "Scored 8.7  Excellent 43 reviews"),
            Node(
                "div",
                {"data-testid": "recommended-units"},
                children=(
                    Node("h4", text="Twin"),
                    text("Free cancellation"),
                ),
            ),
            field("price-for-x-nights", "2 nights ,  2 adults"),
            field("price-and-discounted-price", "$200"),
            field("availability-cta-btn", href=url),
        ),
    )
    store = Node(
        "script",
        {"data-capla-store-data": "apollo"},
        children=(text(json.dumps({"ROOT_QUERY": {"searchQueries": {"search(input)": query}}})),),
    )

    def structured(card: Node) -> str:
        return read(
            trip,
            f"Search results: {trip.location_query}.",
            "## Property Type\n\n[x]\n\nHotels",
            Node("main", children=(card, store)),
        )

    assert f"Property page: {url}" in result
    assert f"Property page: {url}" in structured(card)
    missing = answer(query, request=trip.model_copy(update={"property_name": "Other Inn"}))
    assert "Booking.com returned no dated offer for" in missing
    assert "outside Booking.com" in missing
    assert "105.20/night" in structured(card)
    wrong = field("availability-cta-btn", href=url.replace("42_3_2", "42_6_2"))
    assert "105.20/night" not in structured(replace(card, children=(*card.children[:-1], wrong)))


def test_named_hotel_reports_only_its_own_dated_unavailability() -> None:
    trip = Lookup(
        kind="hotel",
        destination="Lisbon",
        property_name="Sample Inn",
        start="2027-02-09",
        end="2027-02-12",
        adults=2,
    )
    assert "nflt=" not in trip.url and "order=" not in trip.url
    link = "https://www.booking.com/hotel/pt/sample.html?checkin=2027-02-09&checkout=2027-02-12&group_adults=2&no_rooms=1&group_children=0"

    def result(name: str, href: str) -> str:
        card = Node(
            "article",
            {"data-testid": "property-card"},
            children=(
                Node("a", {"data-testid": "title-link", "href": href}),
                Node("span", {"data-testid": "title"}, text=name),
                Node("span", {"data-testid": "address-link"}, text="Lisbon"),
                text("This property is unavailable on our site for your dates"),
            ),
        )
        return read(trip, f"Search results: {trip.location_query}.", "Similar properties", card)

    assert "marks this property unavailable" in result("Sample Inn", link)
    assert "marks this property unavailable" not in result("Other Inn", link)
    assert "marks this property unavailable" not in result(
        "Sample Inn", link.replace("02-09", "02-08")
    )


def test_empty_booking_results_scope_the_named_property() -> None:
    trip = Lookup(
        kind="hotel",
        destination="Lisbon",
        property_name="Example Lodge",
        start="2027-01-15",
        end="2027-01-17",
        compare=True,
    )
    _, reason = select(trip, (), missing="No rooms")
    assert "Booking.com supplied no readable dated offers" in reason and "Example Lodge" in reason
