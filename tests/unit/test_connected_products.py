"""A saved shop URL is input. Only a clean product document may be opened or returned."""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hearth.config import Settings
from hearth.connected_browser.protocol import Authorize, Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate

AMAZON = "https://www.amazon.com"
WALMART = "https://www.walmart.com"
ASIN = "/dp/B0D1XD1ZV3"
ITEM = "/ip/123456789"
# A recorded snapshot of hearth's own fixture article, as a successful capture.
ARTICLE = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text(encoding="utf-8"))

# (layout, source path, exact navigation path). No test makes a shop request.
CASES = [
    ("amazon", ASIN, ASIN),
    ("amazon", "/gp/product/B0D1XD1ZV3", ASIN),
    ("amazon", "/Apple-AirPods-Pro/dp/B0D1XD1ZV3", ASIN),
    ("amazon", ASIN + "/ref=sr_1_3", ASIN),
    ("amazon", ASIN + "?th=1&psc=1", ASIN),
    ("walmart", "/ip/Some-Product-Name/123456789?classType=VARIANT", ITEM),
    ("amazon", "/gp/your-account", None),
    ("amazon", "/gp/your-orders", None),
    ("amazon", "/a/addresses", None),
    ("amazon", "/hz/wishlist/ls/123", None),
    ("amazon", "/gp/cart/view.html", None),
    ("amazon", "/checkout", None),
    ("amazon", "/ap/signin", None),
    ("amazon", ASIN + "/orders", None),
    ("amazon", ASIN + "%2faccount", None),
    ("amazon", ASIN + "/%252e%252e/orders", None),
    ("amazon", "/account/../dp/B0D1XD1ZV3", None),
    ("amazon", ASIN + ";action=checkout", None),
    ("amazon", ASIN + "?view=orders", None),
    ("amazon", ASIN + "#/account", None),
    ("amazon", ASIN + "/ref=next/account", None),
    ("amazon", "/dp//B0D1XD1ZV3", None),
    ("amazon", "/dp/B0D1XD1ZV", None),
    ("amazon", ASIN + "?th=1&th=0", None),
    ("walmart", "/ip/cart", None),
    ("walmart", "/ip/name/123;checkout", None),
    ("walmart", ITEM + "?classType=VARIANT&next=/account", None),
    ("walmart", "/ip/name%5Corders/123", None),
]


@pytest.mark.parametrize(("layout", "path", "target"), CASES)
def test_shop_links(layout: str, path: str, target: str | None) -> None:
    origin = AMAZON if layout == "amazon" else WALMART
    config = Settings(connected_product_pages=[{"origin": origin, "layout": layout}])
    rule = config.connected_product_pages[0]
    assert rule.target(origin + path) == (origin + target if target else None)
    # A redirect or a final document must itself be a product link of the shop. Amazon lands
    # a read of `/dp/ID` on `/dp/ID?th=1` (hearth's own public read of 2026-11-20).
    assert rule.permits(origin + path) is (target is not None)


@pytest.mark.parametrize(
    "entries",
    [
        [{"origin": AMAZON, "layout": ".*"}],
        [{"origin": AMAZON + "/dp", "layout": "amazon"}],
        [{"origin": AMAZON, "layout": "amazon", "automatic_reads_per_hour": -1}],
        [{"origin": AMAZON, "layout": "amazon"}] * 2,
    ],
)
def test_settings_reject_invalid_rules(entries: list[dict[str, object]]) -> None:
    with pytest.raises(ValidationError):
        Settings(connected_product_pages=entries)


@pytest.mark.slow
async def test_reduction_before_dispatch_and_capability_checks_on_navigation() -> None:
    origin = "https://example-forum.com"
    config = Settings(connected_product_pages=[{"origin": origin, "layout": "amazon"}])
    browser = ConnectedBrowser(PolicyGate(config))
    session = browser.connect(Hello(version=1, connected=True, origins=(origin, WALMART)))
    for path in ["/account/../dp/B0D1XD1ZV3", ASIN + "#/cart"]:
        denied = await browser.scrape(origin + path, ScrapeOptions(timeout_s=0.1))
        assert denied.status == "blocked" and browser._commands.empty()
    task = asyncio.create_task(browser.scrape(origin + ASIN + "?th=1", ScrapeOptions()))
    command = await browser.next_command(session)
    url = origin + ASIN
    assert command["url"] == url
    for dest in [url, origin + "/orders", url + "?th=1", url + "?view=orders", WALMART + ASIN]:
        await browser.event(
            session, Authorize(id=command["id"], request="nav", url=dest, method="GET")
        )
        assert (await browser.next_command(session))["allow_filtered"] is (
            dest in {url, url + "?th=1"}
        )
    await browser.event(
        session, Capture(id=command["id"], url=url, final_url=url + "#/orders", snapshot={})
    )
    doc = await task
    assert doc.status == "blocked" and not doc.markdown


async def test_an_automatic_read_opens_the_reduced_link_and_keeps_the_shops_own_selector() -> None:
    # An agent passes the link a search result gave it. The read after a visitor check opens
    # the bare product page, and the shop's own `?th=1` on the final document is accepted.
    origin = "https://example-forum.com"
    config = Settings(
        connected_product_pages=[{"origin": origin, "layout": "amazon"}],
        connected_check_fallback={"origins": [origin]},
    )
    browser = ConnectedBrowser(PolicyGate(config))
    session = browser.connect(Hello(version=1, connected=True, origins=(origin,)))
    for path in ["/gp/your-orders", ASIN + "?view=orders", ASIN + "/orders"]:
        denied = await browser.scrape(
            origin + path, ScrapeOptions(timeout_s=0.1), automatic=True, after="check"
        )
        assert denied.status == "blocked" and browser._commands.empty()
    link = origin + "/Apple-AirPods-Pro" + ASIN + "/ref=sr_1_3"
    task = asyncio.create_task(browser.scrape(link, ScrapeOptions(), automatic=True, after="check"))
    command = await browser.next_command(session)
    url = origin + ASIN
    assert command["url"] == url
    await browser.event(
        session,
        Capture(
            id=command["id"],
            url=url,
            final_url=url + "?th=1",
            title="Fixture article",
            http_status=200,
            headers={"content-type": "text/html"},
            snapshot=ARTICLE,
        ),
    )
    doc = await task
    assert doc.ok and doc.url == url and doc.final_url == url + "?th=1"
