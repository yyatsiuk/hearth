"""Authored shop pages as the public reader sees them: the shop chose a store and a ZIP.

Every place here is invented. The widget markers and line shapes are the shops' own, as
their public pages showed them on 2026-11-26: Target's header ZIP and store buttons and its
"Pickup at" line, Walmart's intent center, banner and "Pickup from" line, Best Buy's "get it
fast" filter.
"""

import json

STORE = "Springfield Mall"
CITY = "Springfield"
ZIP = "00000"
STREET = "100 ELM ST"
PLACES = (STORE, CITY, ZIP, STREET)


def offer(name: str, seller: str) -> str:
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


TARGET = (
    "https://www.target.com/p/desk-lamp/-/A-12345678",
    f"""<title>Desk lamp : Target</title>
<header><button id="zip-code-id-btn" aria-label="Ship to location: {ZIP}"
 data-test="@web/ZipCodeButton/StyledZipCodeButton"><div>
<span data-test="@web/ZipCodeButton/ZipCodeNumber">Ship to {ZIP}</span></div></button>
<button id="web-store-id-msg-btn" aria-label="Store: {STORE}" data-test="@web/StoreName/Button">
<div data-test="@web/StoreName/StoreName"><div><span>{STORE}</span></div></div></button>
<a id="utilityNav-findStores">Find Stores</a></header>
<main>{offer("Desk lamp", "Target")}<h1>Desk lamp</h1>
<div aria-label="Fulfillment">
<div class="fulfillmentCtaLines"><div data-test="text-quill">
<span data-test="text-quill-insert-0">Pickup at {STORE}</span></div>
<div data-test="text-quill"><span data-test="text-quill-insert-0">Ready tomorrow</span></div></div>
<div data-test="text-quill">Ship to {ZIP}</div>
<div data-test="text-quill">Arrives by Wed, Nov 25</div>
<div data-test="text-quill">Out of stock at {STORE}</div></div>
<p>A brass lamp for a small desk. Made in Shelbyville.</p></main>""",
)

WALMART = (
    "https://www.walmart.com/ip/desk-lamp/123",
    f"""<title>Desk lamp - Walmart.com</title>
<header><div data-testid="gic-wrapper"><div data-testid="global-intent-center"><span>
<div><span>{CITY}, {ZIP}</span></div><div><span>{STORE} Store</span></div></span></div></div>
<button data-automation-id="fulfillment-banner">How do you want your items?
<span>{CITY}, {ZIP}</span> • <span>{STORE} Store</span></button>
<div data-automation-id="fulfillment-address"><div>Add an address for shipping and delivery</div>
<div>{CITY}, IL {ZIP}</div><div>Ship to another country</div><div>{STORE} Store</div>
<div>{STREET}, {CITY}, IL {ZIP}</div></div></header>
<main>{offer("Desk lamp", "Walmart.com")}<h1>Desk lamp</h1>
<span itemprop="price">$12.50</span>
<div data-testid="ip-fulfillment-container-div">
<div id="fulfillment-Pickup-content">Pickup as soon as tomorrow at {STORE} Store</div>
<div id="fulfillment-Shipping-content">Shipping, arrives tomorrow to {CITY}, {ZIP}</div>
<section><div><span>Pickup from {STORE} Store</span>
<button aria-label="change {STORE} Store selected. Opens store selection panel">Change</button>
</div></section></div><p>Aisle F5</p></main>""",
)

BESTBUY_SEARCH = (
    "https://www.bestbuy.com/site/searchpage.jsp?st=lamp",
    f"""<title>lamp - Best Buy</title>
<header><div class="store-locator"><a role="button"><div>
<span data-testid="store-locator-your-store">Your store</span><span>{STORE}</span></div></a>
</div></header>
<main><h1>Results for lamp</h1><fieldset><div class="get-it-fast-option-list">
<div class="gif-checkbox-wrapper"><div><label>Pickup · Ready today</label></div>
<div><a><span class="store">{STORE}</span></a></div></div>
<div class="gif-checkbox-wrapper"><div><label>Shipping · Get it today</label></div>
<div><a><span class="shipping-label">{ZIP}</span></a></div></div></div></fieldset>
<ul><li><a href="/site/desk-lamp/1234567.p?skuId=1234567">Desk lamp</a> $12.50
<p>Pick up at {STORE} today</p></li></ul>
<p>Lamps for every desk, from reading lights to clamps, at prices that fit.</p></main>""",
)

TARGET_SEARCH = (
    "https://www.target.com/s?searchTerm=lamp",
    f"""<title>lamp : Target</title>
<header><button id="zip-code-id-btn" aria-label="Ship to location: {ZIP}"><div>
<span>Ship to {ZIP}</span></div></button></header>
<main><h1>Results for lamp</h1><div data-test="product-grid">
<div><a href="/p/desk-lamp/-/A-12345678" aria-label="Desk lamp in brass finish">
<div>$12.50</div><div>Desk lamp Brass</div><div>Condition: New</div>
<div data-test="text-quill"><span>Only 2 left</span> <span>at {STORE}</span></div>
<div>Pickup ready tomorrow</div></a></div></div></main>""",
)

# Pages that name a place for another reason: none of them changes.
UNCHANGED = {
    "store locator on a shop": (
        "https://www.target.com/sl/springfield-mall/0000",
        f"""<title>{STORE} store</title><main><h1>{STORE}</h1>
<div class="store-selector">My store: {STORE}</div><p>{STREET}, {CITY}, IL {ZIP}</p>
<p>Pickup at {STORE} is open from 8 am. Ship to {ZIP} or pick up in store.</p></main>""",
    ),
    "restaurant with its address": (
        "https://www.example-bistro.com/",
        f"""<title>Example Bistro</title><script type="application/ld+json">{
            json.dumps(
                {
                    "@context": "https://schema.org",
                    "@type": "Restaurant",
                    "name": "Example Bistro",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": STREET,
                        "addressLocality": CITY,
                        "addressRegion": "IL",
                        "postalCode": ZIP,
                    },
                }
            )
        }</script><main><h1>Example Bistro</h1><p>Pickup at {STORE} every evening.</p>
<p>Deliver to {CITY} {ZIP} and the next town over.</p></main>""",
    ),
    "job posting": (
        "https://jobs.example.com/postings/123",
        f"""<title>Store associate</title><main><h1>Store associate</h1>
<p>Location: {CITY}, IL {ZIP}</p><p>Work at {STORE} with a small team.</p></main>""",
    ),
}
