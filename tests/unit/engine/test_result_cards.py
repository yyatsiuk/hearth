from dataclasses import replace

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://shop.example/search"
BOX = Rect(200, 120, 380, 40)


def box(tag: str, *children: Node, **attrs: str) -> Node:
    return Node(tag, attrs=attrs, children=children, rect=BOX)


def txt(value: str) -> Node:
    return Node("#text", text=value, rect=BOX)


def price(whole: str, cents: str) -> Node:
    return box(
        "span",
        box("span", txt("$"), **{"class": "price-symbol"}),
        box("span", txt(whole), **{"class": "price-whole"}),
        box("span", txt(cents), **{"class": "price-fraction"}),
        **{"class": "price"},
    )


def card(name: str, amount: str, address: str, *, sponsored: bool = False) -> Node:
    return box(
        "article",
        price(amount, "99"),
        box("h2", box("a", txt(name), href=f"/property/{name.lower()}")),
        box("address", txt(address)),
        box(
            "a",
            txt("271"),
            href=f"/reviews/{name.lower()}",
            **{"aria-label": "4.3 out of 5 stars, 271 ratings"},
        ),
        *((box("span", txt("Sponsored")),) if sponsored else ()),
        box("p", txt("Delivery in two days.")),
        **{"class": "result-card"},
    )


def read(*children: Node, options: ScrapeOptions | None = None) -> str:
    return from_snapshot(
        PageSnapshot(URL, URL, box("main", *children), http_status=200, title="Results"),
        options or ScrapeOptions(),
    ).markdown


def test_repeated_cards_bind_visible_facts_to_the_title() -> None:
    result = read(
        box(
            "section",
            card("Bay", "379", "3204 Main Street", sponsored=True),
            card("Hill", "899", "810 Elm Street"),
            card("Dale", "299", "42 West Avenue"),
        ),
        box(
            "section",
            box("h2", txt("Accessories")),
            box("a", txt("Replacement filters"), href="/filters"),
        ),
    )
    bay = "- [Bay](https://shop.example/property/bay) · Sponsored"
    hill = "- [Hill](https://shop.example/property/hill)"
    dale = "- [Dale](https://shop.example/property/dale)"
    assert bay in result and hill in result and dale in result
    first = result[result.index(bay) : result.index(hill)]
    second = result[result.index(hill) : result.index(dale)]
    assert all(
        field in first
        for field in (
            "$379.99",
            "3204 Main Street",
            "4.3 out of 5 stars, 271 ratings",
            "Delivery in two days.",
        )
    )
    assert "$899.99" in second and "810 Elm Street" in second
    assert "$899.99" not in first and "Sponsored" not in second
    assert "## Accessories" in result and "Replacement filters" in result


def test_result_title_respects_include_links_and_does_not_use_a_neighbor_price() -> None:
    no_price = card("Hill", "899", "810 Elm Street")
    no_price = replace(no_price, children=no_price.children[1:])
    result = read(
        box(
            "ol",
            card("Bay", "379", "3204 Main Street"),
            no_price,
            card("Dale", "399", "42 West Avenue"),
        ),
        options=ScrapeOptions(include_links=False),
    )
    assert "- Hill" in result and "](" not in result
    assert "$" not in result[result.index("- Hill") : result.index("- Dale")]


def test_times_in_link_buttons_survive_and_keep_their_ticket_link() -> None:
    result = read(
        box("h2", txt("Evening show")),
        box("a", box("button", txt("6:30pm")), href="/tickets"),
        box("button", txt("Change location")),
    )
    assert "[6:30pm](https://shop.example/tickets)" in result
    assert "Change location" not in result


def test_rating_label_keeps_the_score_when_only_the_count_is_visible() -> None:
    hidden = replace(txt("4.8 out of 5 stars"), styles={"opacity": "0"})
    rating = box(
        "a",
        hidden,
        txt("2,456"),
        href="/ratings",
        **{"aria-label": "4.8 out of 5 stars, 2,456 ratings"},
    )
    assert "[4.8 out of 5 stars, 2,456 ratings]" in read(box("main", rating))


def test_accessible_amount_verifies_unmarked_split_price_digits() -> None:
    label = txt("current price Now $17.99, Was $25.99")
    price_slot = box(
        "div",
        box("span", txt("Now")),
        box("span", txt("$")),
        box("span", txt("17")),
        box("span", txt("99")),
        box("span", label),
        box("span", txt("$25.99")),
        **{"data-automation-id": "product-price"},
    )
    markdown = read(box("h1", txt("Battery")), price_slot)
    assert "$17.99 · Was $25.99" in markdown
    assert "$1799" not in markdown


def test_hours_tabs_keep_the_day_and_a_closed_label() -> None:
    tabs = box(
        "div",
        box(
            "button",
            box("span", txt("Thursday, November 26")),
            box("span", txt("Closed")),
            role="tab",
        ),
        box(
            "button",
            box("span", txt("Friday, November 27")),
            box("span", txt("6am open")),
            role="tab",
        ),
        role="tablist",
    )
    markdown = read(box("h1", txt("Store hours")), tabs)
    assert "Thursday, November 26 Closed" in markdown
    assert "Friday, November 27 6am open" in markdown


def test_priced_departure_buttons_keep_their_offer_details() -> None:
    train = box(
        "button",
        box("span", txt("£")),
        box("span", txt("102")),
        box("span", txt("Departs: 06:01")),
        box("span", txt("Standard")),
    )
    markdown = read(box("h1", txt("Rail tickets")), train)
    assert "£102 Departs: 06:01 Standard" in markdown


def test_listing_price_highlight_does_not_join_the_availability_label() -> None:
    markdown = read(
        box(
            "div",
            box("mark", txt("$4,110"), **{"class": "prices"}),
            box("mark", txt("2 Bedroom Apartments Available Now")),
        ),
    )
    assert "$4,110\n\n2 Bedroom Apartments Available Now" in markdown
