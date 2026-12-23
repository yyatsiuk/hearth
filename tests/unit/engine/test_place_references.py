"""Place data that refers to itself: the page is still read (extract/place/fields.py)."""

import json

import pytest

from hearth.engine.extract.place.own_words import widget_places
from tests.support.shop_page import reading

SHOP = "https://cafe.example/#shop"
YARD = "https://cafe.example/#yard"
POST = {"@type": "PostalAddress", "streetAddress": "1 Pier Road", "addressLocality": "Springfield"}
Item = dict[str, object]


def cafe(*others: Item, **fields: object) -> str:
    shop = {"@type": "CafeOrCoffeeShop", "@id": SHOP, "name": "Harbour Cafe", **fields}
    graph = {"@context": "https://schema.org", "@graph": [shop, *others]}
    return (
        "<html><head><title>Harbour Cafe</title>"
        f'<script type="application/ld+json">{json.dumps(graph)}</script></head>'
        "<body><main><h1>Harbour Cafe</h1><p>We bake bread every morning.</p></main></body></html>"
    )


@pytest.mark.parametrize(
    "html",
    [
        cafe(address={"@id": SHOP}, telephone="+1 555 010 0100"),
        cafe(location={"@id": SHOP}, telephone="+1 555 010 0100"),
        cafe(
            {"@type": "Place", "@id": YARD, "address": {"@id": SHOP}},
            address={"@id": YARD},
            telephone="+1 555 010 0100",
        ),
    ],
    ids=["address is the shop", "location is the shop", "two places name each other"],
)
def test_an_address_that_refers_back_is_no_address_and_the_page_is_read(html: str) -> None:
    markdown = reading(html).markdown
    assert "We bake bread every morning." in markdown
    assert "+1 555 010 0100" in markdown
    assert "Address" not in markdown


def test_an_address_behind_a_place_and_a_reference_is_still_followed() -> None:
    html = cafe(
        {"@type": "Place", "@id": YARD, "address": {"@id": YARD + "-post"}},
        {**POST, "@id": YARD + "-post"},
        location={"@id": YARD},
    )
    assert "1 Pier Road, Springfield" in reading(html).markdown


@pytest.mark.parametrize("blank", ["\t", "\u00a0", "\u2003"])
def test_a_place_followed_only_by_a_blank_fills_its_piece(blank: str) -> None:
    assert widget_places("Springfield" + blank) == widget_places("Springfield")
    assert widget_places("Springfield")
