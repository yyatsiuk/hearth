import json

import pytest

from tests.support.shop_page import URL, reading


def item(**fields: object) -> dict[str, object]:
    return {"@type": "Product", "name": "Desk lamp", **fields}


def page(data: object, *, head: str = "", body: str = "") -> str:
    return (
        f"<html><head><title>Desk lamp | Store</title>{head}"
        f'<script type="application/ld+json">{json.dumps(data)}</script></head>'
        f"<body><main><h1>Desk lamp</h1>{body}"
        "<p>A lamp made for small desks.</p></main></body></html>"
    )


def test_main_entity_links_its_offer_and_keeps_the_pages_own_text() -> None:
    data = {
        "@graph": [
            {"@type": "WebPage", "@id": URL, "mainEntity": {"@id": "#lamp"}},
            item(
                **{
                    "@id": "#lamp",
                    "brand": {"name": "Workshop"},
                    "offers": {"@id": "#offer"},
                    "aggregateRating": {"ratingValue": "4.7", "reviewCount": 13, "ratingCount": 20},
                }
            ),
            {
                "@id": "#offer",
                "@type": "Offer",
                "price": "0.00",
                "priceCurrency": "EUR",
                "availability": "https://schema.org/InStock",
                "seller": {"name": "North Shop"},
            },
            item(name="Accessory", offers={"price": "900"}),
        ]
    }
    doc = reading(page(data))
    facts, _, body = doc.markdown.partition("*Product facts from JSON-LD.*")
    assert doc.ok and "A lamp made for small desks." in body
    for value in ("Desk lamp", "Workshop", "EUR 0.00", "InStock", "North Shop", "4.7", "13", "20"):
        assert value in facts
    assert "900" not in doc.markdown


def test_nested_microdata_fields_belong_to_their_own_item() -> None:
    html = """<main itemscope itemtype="https://schema.org/Product">
      <h1 itemprop="name">Desk lamp</h1><section itemprop="offers" itemscope itemtype="https://schema.org/Offer">
      <meta itemprop="priceCurrency" content="CAD"><span itemprop="price">14.00</span>
      <link itemprop="availability" href="https://schema.org/PreOrder"></section>
      <div itemprop="brand" itemscope itemtype="https://schema.org/Brand">
      <span itemprop="name">Workshop</span></div></main>"""
    doc = reading(html)
    assert "CAD 14.00" in doc.markdown and "PreOrder" in doc.markdown
    assert doc.meta["product_source"] == "microdata"
    assert "**Brand** Workshop" in doc.markdown


def test_open_graph_fills_an_absent_offer_on_a_declared_product() -> None:
    head = (
        '<meta property="og:type" content="product"><meta property="og:title" content="Desk lamp">'
        '<meta property="product:price:amount" content="12.50">'
        '<meta property="product:price:currency" content="GBP">'
    )
    doc = reading(page(item(), head=head))
    assert "GBP 12.50" in doc.markdown and "Open Graph" in doc.meta["product_source"]


def test_declared_range_and_distinct_offers_are_never_collapsed_into_one_price() -> None:
    group = {"@type": "AggregateOffer", "lowPrice": "12", "highPrice": "20", "priceCurrency": "GBP"}
    doc = reading(page(item(offers=group)))
    assert "GBP 12\u201320" in doc.markdown
    offers = [
        {"price": "12", "priceCurrency": "GBP", "seller": {"name": "A"}},
        {"price": "18", "priceCurrency": "USD", "seller": {"name": "B"}},
    ]
    facts = reading(page(item(offers=offers))).markdown.split("*Product facts")[0].splitlines()
    assert any("GBP 12" in line and "A" in line for line in facts)
    assert any("USD 18" in line and "B" in line for line in facts)


@pytest.mark.parametrize(
    "data,head,body",
    [
        ({"@type": "Review", "itemReviewed": item(offers={"price": 99})}, "", ""),
        ([{"@type": "NewsArticle", "headline": "Review"}, item(url=URL)], "", ""),
        (item(), '<meta property="og:type" content="article">', ""),
        ({"@type": "ItemList", "itemListElement": [item()]}, "", ""),
        ({}, '<meta property="product:price:amount" content="10">', "<p>It costs $10.</p>"),
    ],
)
def test_an_article_or_listing_does_not_read_as_a_product(
    data: object, head: str, body: str
) -> None:
    doc = reading(page(data, head=head, body=body))
    assert "product_source" not in doc.meta and "Product facts" not in doc.markdown
    assert "product_price_missing" not in doc.diagnostics.warnings


def test_missing_price_does_not_borrow_a_related_items_or_list_price() -> None:
    doc = reading(
        page(item(), body='<section><h2>Related items</h2><p class="price">$99.95</p></section>')
    )
    assert "product_price_missing" in doc.diagnostics.warnings


def test_visible_current_price_on_the_item_and_a_different_declared_offer() -> None:
    body = "<div><span>Sale price</span><b>$12.00</b><span>Regular price</span><s>$15.00</s></div>"
    doc = reading(page(item(), body=body))
    assert "product_price_missing" not in doc.diagnostics.warnings
    assert "$12.00" in doc.markdown.split("*Product facts")[0]
    conflict = reading(page(item(offers={"price": "16.00", "priceCurrency": "USD"}), body=body))
    facts = conflict.markdown.split("*Product facts")[0]
    assert "$12.00" in facts and "USD 16.00" in facts
    assert "product_price_mismatch" in conflict.diagnostics.warnings


def test_retail_state_uses_the_requested_item_and_separates_ratings_from_written_reviews() -> None:
    url = "https://www.walmart.com/ip/lamp/123"
    state = {
        "product": {
            "name": "Desk lamp",
            "usItemId": "123",
            "canonicalUrl": "/ip/lamp/123",
            "brand": "Workshop",
            "priceInfo": {
                "unitPrice": {"price": 1},
                "currentPrice": {"price": 12.25, "currencyUnit": "USD"},
            },
            "sellerDisplayName": "Maker",
            "availabilityStatus": "IN_STOCK",
            "averageRating": 4.5,
            "numberOfReviews": 300,
        },
        "reviews": {"reviewsWithTextCount": 27},
    }

    def read() -> str:
        encoded = json.dumps({"props": {"pageProps": {"initialData": {"data": state}}}})
        html = page(
            {},
            head=f'<meta property="og:type" content="product.item">'
            f'<script type="application/json" id="__NEXT_DATA__">{encoded}</script>',
        )
        return reading(html, url=url).markdown

    facts = read().split("*Product facts")[0]
    for text in (
        "USD 12.25",
        "Maker",
        "Workshop",
        "IN_STOCK",
        "4.5",
        "**Ratings** 300",
        "**Reviews** 27",
    ):
        assert text in facts
    state["product"]["usItemId"] = "999"
    assert "12.25" not in read()


def test_product_detail_uses_only_the_price_paired_with_its_asin() -> None:
    url = "https://www.amazon.com/dp/B000000001"

    def price_form(asin: str, price: str) -> str:
        return (
            f'<form><input name="items[0.base][asin]" value="{asin}">'
            f'<input name="items[0.base][customerVisiblePrice][amount]" value="{price}">'
            '<input name="items[0.base][customerVisiblePrice][currencyCode]" value="USD"></form>'
        )

    body = (
        '<h1><span id="productTitle">Desk lamp</span></h1><div id="availability">In Stock</div>'
        '<span id="acrPopover" title="4.1 out of 5 stars"></span>'
        '<span id="acrCustomerReviewText" aria-label="123 Reviews">(123)</span>'
        + price_form("B000000002", "99.99")
        + price_form("B000000001", "12.25")
    )
    doc = reading(body, url=url)
    facts = doc.markdown.split("*Product facts")[0]
    assert "USD 12.25" in facts and "99.99" not in facts
    assert "In Stock" in facts and "4.1" in facts and "123" in facts


def test_a_customer_feedback_box_which_repeats_the_headline_is_not_the_page_item() -> None:
    article = (
        "<article><h1>Desk lamp</h1><p>Our design column.</p>"
        '<aside><script type="application/ld+json">'
        + json.dumps(item(url=URL, offers={"price": 99}))
        + "</script></aside></article>"
    )
    assert "product_source" not in reading(article).meta


def test_related_offer_cannot_supply_a_price_on_an_og_product_page() -> None:
    head = (
        '<meta property="og:type" content="product"><meta property="og:title" content="Desk lamp">'
    )
    doc = reading(page(item(name="Spare bulb", url="/bulbs", offers={"price": "900"}), head=head))
    assert "product_price_missing" in doc.diagnostics.warnings and "900" not in doc.markdown


def test_an_unnamed_relation_cannot_override_the_pages_own_product() -> None:
    head = (
        '<meta property="og:type" content="product"><meta property="og:title" content="Desk lamp">'
    )
    accessory = item(name="Spare bulb", offers={"price": 900})
    assert "product_price_missing" in reading(page(accessory, head=head)).diagnostics.warnings
    own = item(name="Lamp model 12", mainEntityOfPage={"@id": URL}, offers={"price": 12})
    assert "**Price** 12" in reading(page([accessory, own])).markdown


def test_an_open_graph_price_can_supply_currency_for_the_same_declared_amount() -> None:
    head = (
        '<meta property="product:price:amount" content="12.00">'
        '<meta property="product:price:currency" content="CAD">'
    )
    doc = reading(page(item(offers={"price": "12.00"}), head=head))
    assert "**Price** CAD 12.00" in doc.markdown and "Open Graph" in doc.meta["product_source"]


def test_group_offers_keep_the_variant_name_and_an_accessory_price_stays_in_the_body() -> None:
    group = {
        "@type": "ProductGroup",
        "name": "Desk lamp",
        "hasVariant": [
            item(name="Small lamp", offers={"price": 14, "priceCurrency": "GBP"}),
            item(name="Tall lamp", offers={"price": 28, "priceCurrency": "GBP"}),
        ],
    }
    doc = reading(page(group))
    facts = doc.markdown.split("*Product facts")[0].splitlines()
    assert any("GBP 14" in line and "Small lamp" in line for line in facts)
    assert any("GBP 28" in line and "Tall lamp" in line for line in facts)
    related = '<div class="related-products"><p class="price">$9.99</p></div>'
    assert "product_price_missing" in reading(page(item(), body=related)).diagnostics.warnings


def test_aggregate_offer_with_only_nested_sellers_keeps_their_prices() -> None:
    group = {
        "@type": "AggregateOffer",
        "offers": [
            {"@id": "#east"},
            {"@type": "Offer", "price": "12", "priceCurrency": "EUR", "seller": "West"},
        ],
    }
    east = {
        "@id": "#east",
        "@type": "Offer",
        "price": "10",
        "priceCurrency": "EUR",
        "seller": "East",
    }
    doc = reading(page({"@graph": [item(offers=group), east]}))
    lines = doc.markdown.split("*Product facts")[0].splitlines()
    assert any("EUR 10" in line and "East" in line for line in lines)
    assert any("EUR 12" in line and "West" in line for line in lines)
    assert "product_price_missing" not in doc.diagnostics.warnings


def test_a_buy_box_drawn_before_the_item_heading_supplies_its_price() -> None:
    # newegg.com item pages, 2026-11-26: the right column with the current price comes
    # before the item's h1 in the document, so the heading section held no price.
    box = (
        '<div class="product-buy-box"><div class="product-price--x"><ul class="price">'
        '<div class="price-current_2026"><span class="price-current-label"></span>'
        "$<strong>1,197</strong><sup>.99</sup></div></ul><span>Free 30-day Returns</span></div>"
        '<p class="price-financing">$100/mo suggested payments</p>'
        '<label class="product-care-term"><span class="product-care-price">$39.99</span></label>'
        '<div class="product-sellers"><ul class="price"><li class="price-current">$1,230.82</li>'
        "</ul></div></div>"
    )
    related = (
        '<div class="swiper-slide"><ul class="price">'
        '<li class="price-current">$99.95</li></ul></div>'
    )
    html = (
        "<html><head><title>Desk lamp | Store</title>"
        f'<script type="application/ld+json">{json.dumps(item())}</script></head>'
        f"<body><main><h2>Item#: 9SIA3Y</h2>{box}<h1>Desk lamp</h1>"
        "<p>A lamp made for small desks.</p>"
        f"<h2>Similar products</h2>{related}</main></body></html>"
    )
    doc = reading(html)
    facts = doc.markdown.split("*Product facts")[0]
    assert "$1,197.99" in facts and "product_price_missing" not in doc.diagnostics.warnings
    assert "$1,230.82" not in facts and "$99.95" not in facts
