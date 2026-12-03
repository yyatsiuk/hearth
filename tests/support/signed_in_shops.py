"""Authored shop pages as an invented account holder sees them through the user's browser.

Every name, address, ZIP, e-mail, card and member number here is invented. The widget
markers are the shops' own: Target, Walmart and Home Depot as their public pages showed
them signed out on 2026-11-26, Amazon's from `engine/extract/product/fulfillment.py` and its known
buy box. Best Buy refused the signed-out read, so its page carries generic shapes only.
"""

import json
from datetime import UTC, datetime

import pytest

from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions

NAME = "Jordan"
FULL_NAME = "Jordan Example"
EMAIL = "jordan@example.com"
STREET = "742 Example Lane"
ZIP = "00000"
CARD = "ending in 4242"
MEMBER = "9988776655"
WITHHELD = (NAME, EMAIL, STREET, ZIP, CARD, MEMBER)


def _offer(name: str, seller: str) -> str:
    data = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "offers": {
            "@type": "Offer",
            "price": "12.50",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock",
            "seller": {"@type": "Organization", "name": seller},
        },
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


AMAZON = (
    "https://www.amazon.com/dp/B0TESTLAMP",
    f"""<title>Desk lamp</title>
<header id="navbar-main"><div id="navbar">
<a id="nav-global-location-popover-link" role="button"><div id="glow-ingress-block">
<span id="glow-ingress-line1">Deliver to {NAME}</span>
<span id="glow-ingress-line2">Springfield {ZIP}‌</span></div></a>
<a id="nav-link-accountList" href="/gp/css/homepage.html">
<div class="nav-line-1-container"><span>Hello, {NAME}</span></div>
<span class="nav-line-2">Account &amp; Lists</span></a>
<div id="nav-flyout-accountList"><div>Who's shopping? {FULL_NAME}</div>
<a href="/gp/flex/sign-out.html">Not {NAME}? Sign Out</a></div>
<a id="nav-orders" href="/gp/css/order-history">Returns &amp; Orders</a>
</div></header>
<div id="dp"><div id="centerCol"><h1 id="productTitle">Desk lamp</h1>
<div id="corePrice_feature_div"><span class="a-offscreen">$12.50</span></div>
<p>A brass lamp for a small desk.</p></div>
<div id="rightCol"><div id="desktop_buybox">
<div id="deliveryBlock_feature_div"><div id="mir-layout-DELIVERY_BLOCK">
<div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">FREE delivery
<span>Tomorrow</span></div></div></div>
<div id="contextualIngressPt"><div id="contextualIngressPtLabel_deliveryShortLine">
<span>Deliver to\u00a0</span><span>{NAME} - Springfield {ZIP}‌</span></div></div>
<div id="availability"><span>In Stock</span></div>
<div id="merchant-info">Ships from and sold by Example Seller.</div>
<div id="payment-line">Pay with Visa {CARD}</div>
</div></div></div>""",
)

WALMART = (
    "https://www.walmart.com/ip/desk-lamp/123",
    f"""<title>Desk lamp - Walmart.com</title>
<header><div data-testid="global-intent-center" data-dca-ctx="storeSelectionHeader">
<button data-automation-id="fulfillment-banner">How do you want your items?
<span>Springfield, {ZIP}</span> • <span>Springfield Supercenter</span></button>
<div data-automation-id="fulfillment-address">{STREET}, Springfield, IL {ZIP}</div></div>
<nav aria-label="Account and Cart"><a data-dca-name="Account">
<div data-automation-id="headerSignIn"><div>Hi, {NAME}</div><div>Account</div></div></a>
<div data-testid="account-flyout"><div>{FULL_NAME}</div><div>{EMAIL}</div>
<a href="/orders">Purchase History</a></div></nav></header>
<main>{_offer("Desk lamp", "Example Seller")}<h1>Desk lamp</h1>
<span itemprop="price">$12.50</span>
<div data-testid="ip-fulfillment-container-div">
<div id="fulfillment-Pickup-content">Pickup as soon as tomorrow at Springfield Supercenter</div>
<div id="fulfillment-Shipping-content">Shipping, arrives tomorrow to Springfield, {ZIP}</div>
</div><p>Only 2 left at Springfield Supercenter</p></main>""",
)

TARGET = (
    "https://www.target.com/p/desk-lamp/-/A-12345678",
    f"""<title>Desk lamp : Target</title>
<header><button id="zip-code-id-btn" aria-label="Ship to location: {ZIP}"
 data-test="@web/ZipCodeButton/StyledZipCodeButton">
<span data-test="@web/ZipCodeButton/ZipCodeNumber">Ship to {ZIP}</span></button>
<button id="web-store-id-msg-btn" aria-label="Store: Springfield"
 data-test="@web/StoreName/Button"><div data-test="@web/StoreName/StoreName">
<span>Springfield</span></div></button>
<a data-test="@web/AccountLink" id="account-sign-in" aria-label="Account, {NAME}">
<span>Hi, {NAME}</span></a></header>
<main>{_offer("Desk lamp", "Target")}<h1>Desk lamp</h1>
<div aria-label="Fulfillment"><div data-test="text-quill">Ship to {ZIP}</div>
<div data-test="text-quill">Arrives by Wed, Nov 25</div>
<div data-test="text-quill">Only 2 left at Springfield</div></div></main>""",
)

BESTBUY = (
    "https://www.bestbuy.com/site/desk-lamp/1234567.p?skuId=1234567",
    f"""<title>Desk lamp - Best Buy</title>
<header><div class="account-menu"><button>Hi, {NAME}</button>
<div>My Best Buy Member #{MEMBER}</div><div>Signed in as {EMAIL}</div></div>
<div class="store-selector"><span>Your Store: Springfield</span></div></header>
<main>{_offer("Desk lamp", "Best Buy")}<h1>Desk lamp</h1>
<div class="fulfillment"><p>Shipping to {ZIP}</p><p>Get it by Fri, Nov 28</p>
<p>Pick up at Springfield today</p></div></main>""",
)

HOMEDEPOT = (
    "https://www.homedepot.com/p/desk-lamp/123456789",
    f"""<title>Desk lamp - The Home Depot</title>
<header><button data-testid="my-store-button" data-component="HeaderMyStore"
 aria-label="Open drawer to view my store">Springfield<span>Open until 10 pm</span></button>
<button data-testid="delivery-zip-button" data-component="HeaderDeliveryZip"
 aria-label="Open drawer to update zip code">Delivering to {ZIP}</button>
<button data-testid="header-button-Account" aria-label="open drawer to view Account">
Hi, {NAME}</button></header>
<main>{_offer("Desk lamp", "The Home Depot")}<h1>Desk lamp</h1>
<div class="fulfillment"><div>Ship to Home</div><div>Get it by Fri, Nov 28</div>
<div>Delivering to {ZIP}</div><div>Pickup: 12 in stock at Springfield</div></div></main>""",
)

PAGES = {"amazon": AMAZON, "walmart": WALMART, "target": TARGET, "bestbuy": BESTBUY}
PAGES["homedepot"] = HOMEDEPOT


def connected_reading(
    monkeypatch: pytest.MonkeyPatch, url: str, html: str, *, product: bool = True
) -> Document:
    """The production connected reader over an authored page (no Chrome)."""
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snapshot)
    capture = Capture(
        id="fixture",
        url=url,
        final_url=url,
        http_status=200,
        snapshot={"documents": [{"nodes": {}}]},
    )
    return document_from_capture(capture, ScrapeOptions(), product_page=product)
