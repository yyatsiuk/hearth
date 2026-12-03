"""Public catalog addresses are data. No shop or profile is contacted by these tests."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from hearth.config import Settings
from hearth.connected_browser.after_check import listed_origin
from hearth.connected_browser.protocol import Authorize, Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.connected_browser.status import configured_origins
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

# Indexed product paths, also probed with the public reader. Short slugs keep fixtures small.
LINKS = (
    ("amazon.com", "/Lamp/dp/B0D1XD1ZV3/ref=sr_1?th=1", "/dp/B0D1XD1ZV3"),
    ("walmart.com", "/ip/Lamp/123456789?classType=VARIANT", "/ip/123456789"),
    (
        "amazon.co.uk",
        "/Amazon-Basics-AA-Performance-Appearance-Grey/dp/B00MNV8E0C?th=1",
        "/dp/B00MNV8E0C",
    ),
    (
        "amazon.de",
        "/Amazon-Basics-AA-Alkalibatterien-leistungsstark-variieren-Grau/dp/B00MNV8E0C",
        "/dp/B00MNV8E0C",
    ),
    ("amazon.ca", "/dp/B0CLS26CYR/ref=twister_B0CN91MC31?psc=1", "/dp/B0CLS26CYR"),
    (
        "target.com",
        "/p/lego-classic-creative-colorful-bricks-11045/-/A-95046225",
        "/p/-/A-95046225",
    ),
    (
        "bestbuy.com",
        "/site/logitech-mx-master-wireless-laser-mouse-meteorite/6290218.p?skuId=6290218",
        "/site/logitech-mx-master-wireless-laser-mouse-meteorite/6290218.p",
    ),
    ("ebay.com", "/itm/298001118417", "/itm/298001118417"),
    ("etsy.com", "/listing/234195612/ceramic-handmade-coffee-mug-unique", "/listing/234195612"),
    ("homedepot.com", "/p/Husky-16-oz-Hickory-Straight-Hammer-N-H16SHK/309611993", "/p/309611993"),
    (
        "costco.com",
        "/p/-/kirkland-signature-alkaline-aa-batteries-48-count/100796702",
        "/p/-/kirkland-signature-alkaline-aa-batteries-48-count/100796702",
    ),
    ("newegg.com", "/samsung-2tb-990-pro-nvme-2-0/p/N82E16820147861", "/p/N82E16820147861"),
    ("aliexpress.com", "/item/1005006510589628.html", "/item/1005006510589628.html"),
    (
        "aliexpress.us",
        "/item/3256806324274876.html?gatewayAdapt=glo2usa4itemAdapt",
        "/item/3256806324274876.html",
    ),
)


@pytest.mark.parametrize(("host", "link", "bare"), LINKS)
async def test_product_boundaries(host: str, link: str, bare: str) -> None:
    origin = "https://www." + host
    settings = Settings(connected_shops=[{"origin": origin}])
    rule = settings.connected_limit(origin)
    assert rule and rule.target(origin + link) == origin + bare
    assert configured_origins(settings) == (origin,)
    hostile = [
        "/account",
        "/orders/123",
        "/cart",
        "/checkout",
        "/signin",
        "/account/" + bare[1:],
        "/account/.." + bare,
        "/.%2e" + bare,
        bare + "%2faccount",
        bare + "%255Corders",
        bare + ";checkout",
        bare + "/orders",
        bare + "?next=/account",
        bare + "?",
        bare + "#",
        bare + "#/cart",
        bare + "//",
        "/./" + bare[1:],
        bare + "\\orders",
    ]
    denied = [origin + path for path in hostile] + ["https://other.example" + bare]
    assert all(not rule.permits(url) for url in denied)
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(
        Hello(version=1, connected=True, origins=(origin, "https://other.example"))
    )
    task = asyncio.create_task(browser.scrape(origin + link, ScrapeOptions()))
    command = await browser.next_command(session)
    assert command["url"] == origin + bare
    for destination in [origin + link, *denied]:
        await browser.event(
            session, Authorize(id=command["id"], request="nav", method="GET", url=destination)
        )
        assert (await browser.next_command(session))["allow_filtered"] is (
            destination == origin + link
        )
    # URL validation must not collapse the raw path or lose an empty fragment first.
    await browser.event(
        session,
        Capture(
            id=command["id"],
            url=origin + bare,
            final_url=origin + "/account/.." + bare,
            snapshot={},
        ),
    )
    doc = await task
    assert doc.status == "blocked" and not doc.markdown


def test_owner_selects_only_reviewed_exact_origins() -> None:
    for rule in (
        {"origin": "https://www.target.co"},
        {"origin": "http://www.target.com"},
        {"origin": "https://www.target.com", "path": "/account/{id}"},
    ):
        with pytest.raises(ValidationError):
            Settings(connected_shops=[rule])
    target = {"origin": "https://www.target.com"}
    with pytest.raises(ValidationError):
        Settings(connected_shops=[target], connected_read_limits=[target])
    assert Settings(connected_shops=[target]).policy_hash == Settings().policy_hash


@pytest.mark.parametrize(("host", "link", "bare"), LINKS)
@pytest.mark.parametrize("source", ["JSON-LD", "microdata", "missing", "unmarked"])
async def test_connected_product_facts(
    host: str, link: str, bare: str, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if source == "microdata":
        data = """<div itemscope itemtype="https://schema.org/Product">
          <b itemprop="name">Desk lamp</b>
          <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
            <meta itemprop="price" content="14.50"><meta itemprop="priceCurrency" content="CAD">
            <meta itemprop="availability" content="https://schema.org/InStock">
          </div></div>"""
    elif source == "unmarked":
        data = ""
    else:
        item: dict[str, object] = {
            "@type": "Product",
            "name": "Desk lamp",
            "internal": "PRIVATE_FIXTURE",
        }
        if source == "JSON-LD":
            item["offers"] = {
                "@type": "Offer",
                "price": "14.50",
                "priceCurrency": "CAD",
                "availability": "https://schema.org/InStock",
            }
        data = f'<script type="application/ld+json">{json.dumps(item)}</script>'
    body = f"""<title>Desk lamp</title><main><h1>Desk lamp</h1><p>A brass lamp for a small desk.</p>
        {data}<input itemprop="price" value="PRIVATE_FIXTURE">
        <div contenteditable="true">PRIVATE_FIXTURE</div>
        <script>PRIVATE_FIXTURE</script></main>""".encode()
    origin = "https://www." + host
    url = origin + bare
    snapshot = layout_free_snapshot(RawResource(url, url, 200, {}, body, datetime.now(UTC)))
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snapshot)
    settings = Settings(connected_shops=[{"origin": origin}])
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(origin,)))
    task = asyncio.create_task(browser.scrape(origin + link, ScrapeOptions()))
    command = await browser.next_command(session)
    await browser.event(
        session,
        Capture(
            id=command["id"],
            url=url,
            final_url=url,
            http_status=200,
            snapshot={"documents": [{"nodes": {}}]},
        ),
    )
    doc = await task
    assert doc.ok and doc.markdown.startswith("**Product** Desk lamp")
    facts, _, body_text = doc.markdown.partition("*Product facts from")
    assert "A brass lamp" in body_text and "PRIVATE_FIXTURE" not in doc.model_dump_json()
    if source in {"missing", "unmarked"}:
        assert (
            "product_price_missing" in doc.diagnostics.warnings and "No identifiable price" in facts
        )
    else:
        assert source in doc.meta["product_source"]
        assert "CAD 14.50" in facts and "InStock" in facts


@pytest.mark.parametrize(
    ("host", "path", "bare"),
    [
        (
            "bestbuy.com",
            "/product/mx-master/J7H7ZY8XHR/sku/12301810",
            "/product/mx-master/J7H7ZY8XHR",
        ),
        ("bestbuy.com", "/product/mx-master/J7H7ZY8XHR/sku/12301810/reviews", None),
        ("bestbuy.com", "/site/mx-master/6502577.p?skuId=6290218", None),
        (
            "costco.com",
            "/battery-daddy-battery-storage-case.product.100796093.html",
            "/p/-/battery-daddy-battery-storage-case/100796093",
        ),
        ("newegg.com", "/p/3C6-0008-007M5", "/p/3C6-0008-007M5"),
        ("newegg.com", "/p/pl?d=ssd", None),
    ],
)
def test_additional_indexed_routes(host: str, path: str, bare: str | None) -> None:
    origin = "https://www." + host
    rule = Settings(connected_shops=[{"origin": origin}]).connected_shops[0]
    assert rule.target(origin + path) == (origin + bare if bare else None)


@pytest.mark.parametrize(
    ("shop", "link", "bare"),
    [
        *(
            (f"amazon.{country}", "/s?page=2&k=desk%20lamp", "/s?k=desk+lamp&page=2")
            for country in ("com", "co.uk", "de", "ca")
        ),
        ("walmart.com", "/search?page=2&q=desk%20lamp", "/search?q=desk+lamp&page=2"),
        ("target.com", "/s?searchTerm=desk%20lamp", "/s?searchTerm=desk+lamp"),
    ],
)
async def test_search_is_canonical_and_explicit_only(shop: str, link: str, bare: str) -> None:
    origin = "https://www." + shop
    settings = Settings(
        connected_shops=[{"origin": origin}], connected_check_fallback={"origins": [origin]}
    )
    public = Document(
        url=origin + bare,
        final_url=origin + bare,
        status="blocked",
        block=BlockInfo(kind="waf_generic", evidence="Visitor check", suggestion="Stop"),
        fetched_at=datetime.now(UTC),
    )
    assert not listed_origin(public.url, ScrapeOptions(), public, settings)
    rule = settings.connected_shops[0]
    assert rule.target(origin + link) == origin + bare
    for suffix in (
        "&redirect=/cart",
        "&page=-1",
        "&accountId=3",
        "#/checkout",
        "&" + link.split("?")[1],
    ):
        assert rule.target(origin + link + suffix) is None
    browser = ConnectedBrowser(PolicyGate(settings))
    browser.connect(Hello(version=1, connected=True, origins=(origin,)))
    result = await browser.scrape(origin + link, ScrapeOptions(), automatic=True, after="check")
    assert result.status == "blocked"


@pytest.mark.parametrize(
    ("shop", "search", "card", "product", "delivery"),
    [
        (
            "amazon",
            "/s?k=lamp",
            'data-component-type="s-search-result"',
            "/dp/B000000001",
            'data-cy="delivery-block"',
        ),
        (
            "walmart",
            "/search?q=lamp",
            'data-item-id="123"',
            "/ip/123",
            'data-automation-id="badgeTagComponent"',
        ),
        (
            "target",
            "/s?searchTerm=lamp",
            'data-test="product-grid-card"',
            "/p/-/A-12345678",
            'data-test="fulfillment-cell"',
        ),
    ],
)
async def test_only_this_cards_safe_link_and_promise_reach_the_connected_reply(
    shop: str, search: str, card: str, product: str, delivery: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = f"https://www.{shop}.com"
    url = origin + search
    html = f"""<title>Search</title><main><h1>Results</h1><div {card}>
        <a href="{product}?tracking=x"><h2>Desk lamp</h2></a>
        <span data-test="product-price">$12</span>
        <span {delivery}>Pickup tomorrow</span><aside class="related">
        <b {delivery}>Wrong promise</b></aside></div><a href="/account">Account</a></main>"""
    snap = layout_free_snapshot(RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC)))
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snap)
    settings = Settings(connected_shops=[{"origin": origin}])
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(origin,)))
    task = asyncio.create_task(browser.scrape(url, ScrapeOptions()))
    command = await browser.next_command(session)
    await browser.event(
        session,
        Capture(id=command["id"], url=url, final_url=url, snapshot={"documents": [{"nodes": {}}]}),
    )
    doc = await task
    assert doc.markdown == f"- [Desk lamp]({origin}{product}) · $12 · Pickup tomorrow"
    assert doc.links == (origin + product,) and not doc.cached


async def test_a_product_call_reads_only_an_opted_in_shops_own_search() -> None:
    walmart, limited, amazon = (
        "https://www.walmart.com",
        "https://www.target.com",
        "https://www.amazon.com",
    )
    settings = Settings(
        connected_shops=[{"origin": walmart}, {"origin": amazon}],
        connected_read_limits=[{"origin": limited}],
        connected_offers_search={"origins": [walmart, limited]},
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(walmart, limited, amazon)))
    # A path rule is not a configured shop, and a shop without the opt-in runs no search for
    # a product call: no tab opens for either.
    for search in (limited + "/s?searchTerm=lamp", amazon + "/s?k=lamp"):
        refused = await browser.scrape(search, ScrapeOptions(), automatic=True, after="offers")
        assert refused.status == "blocked" and browser._commands.empty()
    task = asyncio.create_task(
        browser.scrape(
            walmart + "/search?q=desk%20lamp", ScrapeOptions(), automatic=True, after="offers"
        )
    )
    command = await browser.next_command(session)
    search = walmart + "/search?q=desk+lamp"
    assert command["url"] == search
    for dest in [search, walmart + "/search?q=cart", walmart + "/account", walmart + "/ip/123"]:
        await browser.event(
            session, Authorize(id=command["id"], request="nav", url=dest, method="GET")
        )
        assert (await browser.next_command(session))["allow_filtered"] is (dest == search)
    await browser.event(
        session, Capture(id=command["id"], url=search, final_url=search + "&page=2", snapshot={})
    )
    assert (await task).status == "blocked"  # another search page is never captured
