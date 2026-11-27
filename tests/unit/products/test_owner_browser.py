"""A store the owner set up as a connected shop is read through their browser.

Through the real `offers` front door and the real connected browser (grant, catalog search
route, identity withholding, hourly ledger). The fake public reader refuses the stores a
test names and fails the test if it is ever asked for amazon.com; the fake extension side
answers each read command only after checking it is the expected search address.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.support.reply_service import installed_replies

from hearth.cars.contracts import ReadTarget
from hearth.config import Settings, hearth_home
from hearth.connected_browser import quota
from hearth.connected_browser.protocol import Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.daemon import offer_products
from hearth.engine.direct import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.mcp_server import server
from hearth.models import BlockInfo, Document
from hearth.policy import PolicyGate
from hearth.products.contracts import ProductPage

AT = datetime(2026, 11, 26, tzinfo=UTC)
WALMART, AMAZON = "https://www.walmart.com", "https://www.amazon.com"
ASKED = {"kind": "product", "model": "Sony WH-1000XM6", "features": ["black"]}
WALMART_SEARCH = f"{WALMART}/search?q=Sony+WH-1000XM6+black"
AMAZON_SEARCH = f"{AMAZON}/s?k=Sony+WH-1000XM6+black"
# Synthetic account details: none may reach the reply.
NAME, CITY, ZIP = "Alex Example", "Exampletown", "00000"
PAGES = {
    WALMART_SEARCH: """<title>Search</title><main><div data-item-id="123">
        <a href="/ip/sony-wh-1000xm6/123?classType=REGULAR">
        <span data-automation-id="product-title">Sony WH-1000XM6 Headphones, Black</span></a>
        <span data-automation-id="product-price">$348.00</span>
        <span data-automation-id="badgeTagComponent">Free shipping, arrives tomorrow</span>
        </div></main>""",
    AMAZON_SEARCH: f"""<title>Amazon.com : sony</title><header>
        <div id="glow-ingress-block">Deliver to {NAME} - {CITY} {ZIP}</div></header><main>
        <div data-component-type="s-search-result"><a href="/Sony-WH1000XM6/dp/B0F1XM6BLK">
        <h2>Sony WH-1000XM6 Wireless Noise Canceling Headphones, Black</h2></a>
        <span class="a-price"><span class="a-offscreen">$329.99</span></span>
        <span data-cy="delivery-block">Deliver to {NAME} - {CITY} {ZIP}</span></div></main>""",
}


def _public(refused: tuple[str, ...]) -> type:
    class Reader:
        def __init__(self, engine: object) -> None:
            self.engine = engine

        async def __call__(self, target: ReadTarget) -> Document:
            url = target.url
            assert "amazon.com" not in url, "the public reader is never asked for Amazon"
            if any(host in url for host in refused):
                block = BlockInfo(kind="perimeterx", evidence="challenge", suggestion="")
                return Document(
                    url=url, final_url=url, status="blocked", http_status=200, block=block,
                    fetched_at=AT,
                )  # fmt: skip
            return ProductPage(url=url, final_url=url, status="ok", fetched_at=AT)

    return Reader


def _owner(
    monkeypatch: pytest.MonkeyPatch, shops: list[dict[str, Any]], refused: tuple[str, ...]
) -> tuple[ConnectedBrowser, str]:
    settings = Settings(connected_shops=shops, connected_browser={"allow_mcp": True})
    browser = ConnectedBrowser(PolicyGate(settings))
    origins = tuple(shop["origin"] for shop in shops)
    session = browser.connect(Hello(version=1, connected=True, origins=origins))
    installed_replies(monkeypatch, settings=settings, connected=browser)
    monkeypatch.setattr(offer_products, "ProductReader", _public(refused))

    def snapshot(*_: object, url: str, **__: object) -> object:
        return layout_free_snapshot(RawResource(url, url, 200, {}, PAGES[url].encode(), AT))

    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", snapshot)
    return browser, session


async def _reads(browser: ConnectedBrowser, session: str) -> list[dict[str, object]]:
    """Every read command still waiting for the extension (cancels are bookkeeping)."""
    found = []
    while True:
        try:
            command = await asyncio.wait_for(browser.next_command(session), 0.3)
        except TimeoutError:
            return found
        if command["type"] == "read":
            found.append(command)


async def _call(browser: ConnectedBrowser, session: str, *expected: str) -> str:
    """One offers call; the extension side answers exactly the expected search addresses."""
    task = asyncio.create_task(server.call_tool("offers", ASKED))
    for url in expected:
        command = await asyncio.wait_for(browser.next_command(session), 10)
        assert (command["type"], command["url"]) == ("read", url)
        await browser.event(
            session,
            Capture(
                id=str(command["id"]),
                url=url,
                final_url=url,
                snapshot={"documents": [{"nodes": {}}]},
            ),
        )
    reply = await task
    assert await _reads(browser, session) == []  # no other read through the owner's browser
    return str(reply.content[0].text)


def _spent(origin: str) -> int:
    return quota.counts(hearth_home() / "connected-reads.sqlite3").get(quota.origin_key(origin), 0)


async def test_a_refused_store_set_up_as_a_connected_shop_is_read_through_the_owners_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shops = [{"origin": WALMART, "automatic_reads_per_hour": 2}]
    browser, session = _owner(monkeypatch, shops, refused=("walmart.com",))
    text = await _call(browser, session, WALMART_SEARCH)
    assert "1. $348.00 at Walmart, through the owner's browser · free shipping" in text
    assert "Sources · Walmart, through the owner's browser, 1 offers, 1 for this product" in text
    assert "stores read" not in text.splitlines()[0]  # read, though the public reader refused
    assert _spent(WALMART) == 1
    # A second identical call inside the hour counts against the same allowance.
    await _call(browser, session, WALMART_SEARCH)
    assert _spent(WALMART) == 2
    # The allowance is used up: said, and no read reaches the owner's browser.
    first = (await _call(browser, session)).splitlines()[0]
    assert "5 of 6 stores read; Walmart: refused (perimeterx check), and its hourly" in first
    assert "allowance of reads through the owner's browser is used up" in first
    assert _spent(WALMART) == 2


async def test_amazon_is_read_only_through_the_owners_browser_and_never_shows_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser, session = _owner(monkeypatch, [{"origin": WALMART}], refused=())
    assert "Amazon" not in await _call(browser, session)  # not a configured shop: not asked
    browser, session = _owner(monkeypatch, [{"origin": AMAZON}], refused=())
    text = await _call(browser, session, AMAZON_SEARCH)
    assert f"1. $329.99 at Amazon, through the owner's browser · <{AMAZON}/dp/B0F1XM6BLK>" in text
    assert "Amazon read through the owner's browser, which answers for the account's" in text
    assert not any(word in text for word in (NAME, CITY, ZIP, "Deliver to"))
    assert _spent(AMAZON) == 1


async def test_a_refused_store_that_is_not_set_up_gets_a_hint_and_no_owner_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser, session = _owner(monkeypatch, [{"origin": WALMART}], refused=("target.com",))
    first = (await _call(browser, session)).splitlines()[0]
    assert "5 of 6 stores read; Target: refused (perimeterx check); Target can be read" in first
    assert first.count("through the owner's browser once set up as a connected shop") == 1
    assert 'docs/CONNECTED_BROWSER.md, "Set up a shop"' in first
    assert _spent(WALMART) == 0
