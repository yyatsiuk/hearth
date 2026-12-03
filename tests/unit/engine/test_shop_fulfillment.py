import re
from datetime import UTC, datetime

import pytest

from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import ScrapeOptions
from tests.support.shop_page import reading

# The store and ZIP the shop chose for the reader are withheld (engine/extract/place/own.py).
STORE = "\\[the reader's own store is withheld\\]"
PLACE = "\\[the reader's own place is withheld\\]"

AMAZON = """
<div id="glow-ingress-block"><span id="glow-ingress-line1">Deliver to</span>
<span id="glow-ingress-line2">Test City 00000</span></div>
<div id="deliveryBlock_feature_div">
<div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">
<i>Tomorrow</i></div></div>
<span id="acrPopover" title="4.2 out of 5 stars">4.2</span>
<span id="acrCustomerReviewText" aria-label="12 reviews">(12)</span>
<span id="acrPopover" hidden title="1 star"></span>
"""
WALMART = """
<div data-testid="ip-fulfillment-container-div"><div id="fulfillment-Pickup-content">
Pickup as soon as tomorrow at Test Store</div></div>
<button data-automation-id="fulfillment-banner">How do you want your items?
<span>Test City, 00000</span> • <span>Test Store</span></button>
"""
TARGET = """
<div id="above-the-fold-information"><div aria-label="Fulfillment">
<div data-test="text-quill">Ship to 00000</div><div data-test="text-quill">
Arrives by Wed, Nov 25</div></div><div data-test="ratingFeedbackContainer">
<button data-test="rating-stars"
 aria-label="Average customer rating is 4 out of 5 stars with 9 reviews.">4</button>
</div></div>
"""


@pytest.mark.parametrize(
    ("url", "markup", "expected"),
    [
        *(
            (
                f"https://www.amazon.{country}/dp/B000000001",
                AMAZON,
                (
                    "**Delivery** Tomorrow",
                    f"**Location** Deliver to {PLACE}",
                    "**Rating** 4.2 out of 5 stars",
                    "**Reviews** 12",
                ),
            )
            for country in ("com", "co.uk", "de", "ca")
        ),
        (
            "https://www.walmart.com/ip/123",
            WALMART,
            (
                f"**Pickup** Pickup as soon as tomorrow at {STORE}",
                f"**Location** {PLACE} • {STORE}",
            ),
        ),
        (
            "https://www.target.com/p/-/A-12345678",
            TARGET,
            (
                "**Delivery** Arrives by Wed, Nov 25",
                f"**Location** Ship to {PLACE}",
                "**Reviews** 9",
            ),
        ),
    ],
)
@pytest.mark.parametrize("connected", [False, True])
def test_visible_facts_belong_to_this_item(
    url: str,
    markup: str,
    expected: tuple[str, ...],
    connected: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    neighbor = (
        markup.replace(
            "Tomorrow", "OTHER OFFER: FREE delivery Tomorrow. Order within 3 hrs 51 mins"
        )
        .replace("Pickup as soon as tomorrow", "OTHER OFFER")
        .replace("Arrives by Wed, Nov 25", "OTHER OFFER")
    )
    html = (
        '<title>Lamp</title><meta property="og:type" content="product">'
        f'<h1 id="productTitle">Lamp</h1><aside class="similar-items">{neighbor}</aside>{markup}'
    )
    doc = reading(html, url=url)
    if connected:
        snap = layout_free_snapshot(
            RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
        )
        monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snap)
        cap = Capture(
            id="fixture",
            url=url,
            final_url=url,
            http_status=200,
            snapshot={"documents": [{"nodes": {}}]},
        )
        doc = document_from_capture(cap, ScrapeOptions(), product_page=True)
        # The user's browser shows the account's saved location; that read withholds it.
        expected = tuple(line for line in expected if "own place" not in line)
        assert " 00000" not in doc.model_dump_json()
    assert not re.search(r"\b00000\b|Test City|Test Store", doc.model_dump_json())
    facts = doc.markdown.partition("*Product facts")[0]
    assert all(line in facts for line in expected), facts
    assert "OTHER OFFER" not in facts
    alone = reading(html.removesuffix(markup), url=url).markdown.partition("*Product facts")[0]
    assert "**Delivery**" not in alone and "**Pickup**" not in alone


def test_ebay_delivery_from_item_section_only() -> None:
    doc = reading(
        '<meta property="og:type" content="product"><h1>Lamp</h1>'
        '<div class="related"><div class="ux-labels-values--delivery">Wrong date</div></div>'
        '<div class="ux-labels-values--delivery">Estimated Nov 25-27</div>',
        url="https://www.ebay.com/itm/123456789012",
    )
    facts = doc.markdown.partition("*Product facts")[0]
    assert "**Delivery** Estimated Nov 25-27" in facts and "Wrong date" not in facts


@pytest.mark.parametrize(
    ("url", "layout", "location"),
    [
        ("https://www.walmart.com/search?q=lamp&sort=price_low", WALMART, f"{PLACE} • {STORE}"),
        (
            "https://www.target.com/c/lamps",
            '<button id="zip-code-id-btn">Ship to 00000</button>',
            f"Ship to {PLACE}",
        ),
    ],
)
def test_public_listings_show_their_location_with_filters_or_category_paths(
    url: str, layout: str, location: str
) -> None:
    doc = reading(f"<h1>Desk lamps</h1>{layout}<main>Lamp $12.50</main>", url=url)
    first = doc.markdown.splitlines()[0]
    assert first.startswith("**Location**") and location in first


def test_short_buybox_without_a_delivery_slot_keeps_just_the_day() -> None:
    doc = reading(
        '<h1 id="productTitle">Lamp</h1><div id="deliveryBlockMessage"><i>Tomorrow</i></div>'
        '<section class="similar-items">FREE delivery Tomorrow. Order within 1 hr.</section>',
        url="https://www.amazon.com/gp/product/B000000001",
    )
    facts = doc.markdown.partition("*Product facts")[0]
    assert "- **Delivery** Tomorrow\n" in facts and "Order within" not in facts


def test_customer_feedback_and_shortcut_heading_do_not_replace_the_primary_catalog_item() -> None:
    doc = reading(
        "<title>Lamp in brass</title><h1>Product summary keyboard shortcut</h1>"
        '<script type="application/ld+json">{"@type":"Review","name":"Review"}</script>'
        '<h1><span id="productTitle">Desk lamp</span></h1><span hidden id="productTitle"></span>'
        '<div id="corePrice_feature_div"><span class="a-offscreen">$12.50</span></div>',
        url="https://www.amazon.com/dp/B000000001",
    )
    assert doc.markdown.startswith("**Product** Desk lamp\n- **Price** $12.50")


@pytest.mark.parametrize("country", ["com", "us"])
def test_aliexpress_item_sidebar_excludes_neighboring_tiles(country: str) -> None:
    def shipping(text: str) -> str:
        return (
            f'<div class="dynamic-shipping"><div class="dynamic-shipping-line">{text}</div></div>'
        )

    doc = reading(
        '<meta property="og:type" content="product"><h1>Desk lamp</h1>'
        f'<section class="slider-card-item">{shipping("Delivery: Today")}</section>'
        f'<div class="pdp-body-top-right">{shipping("Delivery: Nov. 24 - Nov. 26")}</div>',
        url=f"https://www.aliexpress.{country}/item/1234567890123.html",
    )
    facts = doc.markdown.partition("*Product facts")[0]
    assert "**Delivery** Delivery: Nov. 24 - Nov. 26" in facts and "Today" not in facts


def test_an_unmarked_similar_item_section_cannot_supply_the_only_promise() -> None:
    related = "<section><h2>Similar item with fast delivery</h2>" + AMAZON + "</section>"
    facts = reading(
        '<h1 id="productTitle">Lamp</h1>' + related, url="https://www.amazon.com/dp/B000000001"
    ).markdown.partition("*Product facts")[0]
    assert "**Delivery**" not in facts and "**Reviews**" not in facts
