"""Marketplace prices through the public snapshot and the connected reader's redaction."""

import json
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from hearth.connected_browser import catalog
from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.direct import RawResource
from hearth.engine.documents import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions

URL = "https://workshop.example/items/123"
type Reader = Callable[[str], Document]


def offer(seller: str, sku: str, price: str | int = 348, **fields: str) -> dict[str, object]:
    return {
        "@type": "Offer",
        "price": price,
        "priceCurrency": "USD",
        "sku": sku,
        "seller": {"name": seller},
        "itemCondition": "https://schema.org/NewCondition",
        "availability": "https://schema.org/InStock",
        **fields,
    }


def product(offers: list[dict[str, object]], **fields: object) -> dict[str, object]:
    return {
        "@type": "Product",
        "name": "Desk lamp",
        "url": URL,
        "sku": "123",
        "offers": offers,
        **fields,
    }


def page(data: object, body: str = "", head: str = "") -> str:
    return (
        f"<html><head><title>Desk lamp</title>{head}"
        f'<script type="application/ld+json">{json.dumps(data)}</script></head>'
        f"<body><main><h1>Desk lamp</h1>{body}<p>The brass shade tilts.</p></main></body></html>"
    )


@pytest.fixture(params=["public", "connected"])
def read(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Reader:
    def render(markup: str) -> Document:
        snap = layout_free_snapshot(
            RawResource(URL, URL, 200, {}, markup.encode(), datetime.now(UTC))
        )
        if request.param == "public":
            return from_snapshot(snap, ScrapeOptions())
        monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snap)
        capture = Capture(
            id="fixture",
            url=URL,
            final_url=URL,
            http_status=200,
            snapshot={"documents": [{"nodes": {}}]},
        )
        return document_from_capture(capture, ScrapeOptions(), product_page=True)

    return render


def test_four_sellers_agree_on_one_price(read: Reader) -> None:
    offers = [
        offer("East", "abc"),
        offer("North", "def", "348.00"),
        offer("Maker", "123"),
        offer("West", "ghi"),
    ]
    doc = read(page(product(offers), "<p>Pickup</p><p>Shipping</p>"))
    facts = doc.markdown.partition("*Product facts")[0]
    assert doc.ok and "product_price_missing" not in doc.diagnostics.warnings
    assert facts.count("**Price**") == 1
    assert "- **Price** USD 348\n" in facts
    assert "- **Seller** Maker" in facts and "- **Availability** In stock" in facts


@pytest.mark.parametrize(
    ("sku", "seller", "head"),
    [
        ("123", "Independent merchant", ""),
        ("catalogue-id", "Workshop", ""),
        ("catalogue-id", "North Market", '<meta property="og:site_name" content="North Market">'),
    ],
)
def test_item_offer_is_selected_and_other_sellers_have_their_own_range(
    read: Reader, sku: str, seller: str, head: str
) -> None:
    offers = [
        offer("East", "e", 405),
        offer(seller, sku, 348, availability="OutOfStock"),
        offer("West", "w", 399),
    ]
    facts = read(page(product(offers), head=head)).markdown.partition("*Product facts")[0]
    assert "- **Price** USD 348\n" in facts
    assert f"- **Seller** {seller}" in facts and "- **Availability** Out of stock" in facts
    assert "- **Other sellers** USD 399\u2013405" in facts


@pytest.mark.parametrize(
    "other",
    [
        {"priceCurrency": "CAD"},
        {"itemCondition": "https://schema.org/UsedCondition"},
    ],
)
def test_unattributed_currency_or_condition_keeps_each_sellers_offer(
    read: Reader, other: dict[str, str]
) -> None:
    offers = [offer("East", "e"), offer("West", "w", **other)]
    facts = read(page(product(offers))).markdown.partition("*Product facts")[0]
    assert facts.count("**Price**") == 2 and "**Other sellers**" not in facts
    assert any("USD 348" in line and "East" in line for line in facts.splitlines())
    assert any("348" in line and "West" in line for line in facts.splitlines())


def test_item_url_identified_by_page_canonical_with_customer_review(read: Reader) -> None:
    canonical = "/items/brass-lamp/123"
    data = [product([offer("Maker", "123")], url=canonical), {"@type": "Review", "name": "Good"}]
    head = f'<link rel="canonical" href="{canonical}"><meta property="og:type" content="product">'
    doc = read(page(data, head=head))
    assert "product_price_missing" not in doc.diagnostics.warnings
    assert "- **Price** USD 348" in doc.markdown


@pytest.mark.parametrize("kind", ["SearchResultsPage", "CollectionPage", "ItemList"])
def test_listing_with_multiple_products_is_never_promoted(read: Reader, kind: str) -> None:
    data = [
        {"@type": kind},
        product([offer("Maker", "123")], url=""),
        product([offer("East", "e", 900)], name="Desk stand", url="/items/stand"),
    ]
    doc = read(page(data))
    # Even forcing the connected product parser cannot turn cards into the page price.
    assert "**Price** USD" not in doc.markdown and "**Seller**" not in doc.markdown


@pytest.mark.parametrize(
    "read",
    [
        "public",
        pytest.param(
            "connected",
            marks=pytest.mark.xfail(
                strict=True,
                reason="Connected body redaction strips aria-hidden before distillation",
            ),
        ),
    ],
    indirect=True,
)
def test_price_copies_collapse_only_with_matching_hidden_siblings(read: Reader) -> None:
    body = (
        '<div><span>$348.00</span><span aria-hidden="true">$</span>'
        '<span aria-hidden="true">348</span><span aria-hidden="true">00</span></div>'
        '<p><span>$89.99</span><span aria-hidden="true">$89.99</span></p>'
    )
    doc = read(page(product([offer("Maker", "123")]), body))
    text = doc.markdown.partition(".*")[2]
    assert text.count("$348.00") == 1 and "$34800" not in text
    assert text.count("$89.99") == 1


def test_real_second_prices_survive_even_next_to_screen_reader_text(read: Reader) -> None:
    body = (
        '<div><span class="sr-only">$348.00</span> <span aria-hidden="true">$458.00</span></div>'
        "<p><span>$89.99</span> <span>$89.99</span></p>"
        '<p><span>$14.99</span> <span aria-hidden="true">€14.99</span></p>'
    )
    text = read(page(product([]), body)).markdown.partition(".*")[2]
    assert "$348.00 $458.00" in text and "$89.99 $89.99" in text
    assert "$14.99 €14.99" in text


def test_consensus_without_a_primary_seller_keeps_each_sellers_stock(read: Reader) -> None:
    offers = [offer("East", "e", "348.00", availability="OutOfStock"), offer("West", "w")]
    facts = read(page(product(offers))).markdown.partition("*Product facts")[0]
    assert facts.count("**Price**") == 1 and "USD 348" in facts
    assert "East" in facts and "Out of stock" in facts and "West" in facts and "In stock" in facts


def test_other_sellers_range_never_combines_currencies_or_conditions(read: Reader) -> None:
    offers = [
        offer("Maker", "123"),
        offer("East", "e", 300, priceCurrency="CAD"),
        offer("West", "w", 90, itemCondition="UsedCondition"),
    ]
    facts = read(page(product(offers))).markdown.partition("*Product facts")[0]
    assert "- **Price** USD 348\n" in facts
    others = facts.split("**Other sellers**")[1]
    assert (
        "CAD 300" in others and "USD 90" in others and "Used" in others and "\u2013" not in others
    )


def test_variant_group_with_identical_prices_keeps_both_variants(read: Reader) -> None:
    group = {
        "@type": "ProductGroup",
        "name": "Desk lamp",
        "hasVariant": [
            product([offer("Maker", "123")], name="Small"),
            product([offer("Maker", "124")], name="Large"),
        ],
    }
    facts = read(page(group)).markdown.partition("*Product facts")[0]
    assert facts.count("**Price** USD 348") == 2 and "Small" in facts and "Large" in facts


def test_separate_products_with_no_page_identity_do_not_inherit_the_heading(read: Reader) -> None:
    data = [
        product([offer("Maker", "123")], url=""),
        product([offer("Annex", "124")], name="Reading light", sku="124", url=""),
    ]
    doc = read(page(data, '<span class="price">$348.00</span>'))
    assert "product_source" not in doc.meta


def test_review_box_cannot_override_a_link_to_a_different_product(read: Reader) -> None:
    data = [product([offer("Maker", "123")], url="/items/999"), {"@type": "Review"}]
    doc = read(page(data, head='<meta property="og:type" content="product">'))
    assert "**Price** USD" not in doc.markdown


def test_item_offered_references_must_identify_the_same_product(read: Reader) -> None:
    east = {**offer("East", "e"), "itemOffered": {"@id": "#lamp"}}
    west = {**offer("West", "w"), "itemOffered": {"@id": "#lamp"}}
    data = {**product([east, west]), "@id": "#lamp"}
    facts = read(page(data)).markdown.partition("*Product facts")[0]
    assert facts.count("**Price**") == 1
    different = {**west, "itemOffered": {"@id": "#other"}}
    facts = read(page({**data, "offers": [east, different]})).markdown.partition("*Product facts")[
        0
    ]
    assert facts.count("**Price**") == 2


def test_sku_selects_price_even_when_another_offer_does_not_name_a_seller(read: Reader) -> None:
    offers = [offer("", "a", 199), offer("Maker", "123"), offer("West", "b", 305)]
    facts = read(page(product(offers))).markdown.partition("*Product facts")[0]
    assert "- **Price** USD 348\n" in facts
    assert "**Other sellers** USD 305" in facts and "**Other offers** USD 199" in facts


def test_labels_do_not_hide_second_price_with_a_different_decimal_position(read: Reader) -> None:
    body = '<p><span>$34.80</span> <span aria-hidden="true">$348.0</span></p>'
    text = read(page(product([]), body)).markdown.partition(".*")[2]
    assert "$34.80 $348.0" in text


def test_one_sellers_different_skus_stay_identifiable(read: Reader) -> None:
    offers = [offer("Maker", "small"), offer("Maker", "large")]
    facts = read(page(product(offers))).markdown.partition("*Product facts")[0]
    assert "small" in facts and "large" in facts


def test_page_reference_cannot_move_a_foreign_product_onto_a_review(read: Reader) -> None:
    data = {
        "@graph": [
            {"@type": "WebPage", "url": URL, "mainEntity": {"@id": "#other"}},
            {**product([offer("East", "a")], url="/items/999"), "@id": "#other"},
            {"@type": "Review"},
        ]
    }
    assert "**Price** USD" not in read(page(data)).markdown


def test_a_recommendation_list_can_accompany_a_product_with_its_own_url(read: Reader) -> None:
    data = [product([offer("Maker", "123")]), {"@type": "ItemList", "name": "Accessories"}]
    assert "- **Price** USD 348" in read(page(data)).markdown


def test_catalog_alias_must_keep_the_item_id(read: Reader, monkeypatch: pytest.MonkeyPatch) -> None:
    route = catalog.Route(bare="/items/{id}", aliases=("/items/{slug}/{id}",), id=r"\d+")
    layout = catalog.Layout(hosts=("www.workshop.example",), routes=(route,))
    monkeypatch.setattr(catalog, "_paths", catalog._paths.__wrapped__)
    monkeypatch.setattr(catalog, "_layouts", lambda: {"fixture": layout})
    monkeypatch.setattr(catalog, "_origins", lambda: {"https://www.workshop.example": "fixture"})
    for number in ("123", "999"):
        alias = "/items/brass-lamp/" + number
        markup = page(
            product([offer("Maker", number)], url=alias),
            head=f'<link rel="canonical" href="{alias}">' if number == "999" else "",
        )
        assert ("**Price** USD 348" in read(markup).markdown) == (number == "123")


def test_sources_cannot_fill_a_used_offer_with_a_new_price(read: Reader) -> None:
    used = {"seller": {"name": "East"}, "itemCondition": "UsedCondition"}
    markup = """<div itemscope itemtype="https://schema.org/Product">
        <meta itemprop="name" content="Desk lamp">
        <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        <meta itemprop="price" content="348"><meta itemprop="priceCurrency" content="USD">
        <meta itemprop="itemCondition" content="NewCondition"></div></div>"""
    facts = read(page(product([used]), markup)).markdown.partition("*Product facts")[0]
    assert "**Price** USD 348" in facts and "**Condition** NewCondition" in facts
    assert "East" not in facts and "UsedCondition" not in facts
