"""A saved shop URL is input. Only a clean product document may be opened or returned."""

import asyncio

import pytest
from pydantic import ValidationError

from hearth.config import Settings
from hearth.connected_browser.protocol import Authorize, Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import ScrapeOptions
from hearth.policy import PolicyGate

AMAZON = "https://www.amazon.com"
WALMART = "https://www.walmart.com"
ASIN = "/dp/B0D1XD1ZV3"
ITEM = "/ip/123456789"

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
    # An HTTP redirect or a final SPA document never gets rewritten after navigation.
    assert rule.permits(origin + path) is (path == target)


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
    for dest in [url, origin + "/orders", url + "?th=1", WALMART + ASIN]:
        await browser.event(
            session, Authorize(id=command["id"], request="nav", url=dest, method="GET")
        )
        assert (await browser.next_command(session))["allowed"] is (dest == url)
    await browser.event(
        session, Capture(id=command["id"], url=url, final_url=url + "#/orders", snapshot={})
    )
    doc = await task
    assert doc.status == "blocked" and not doc.markdown
