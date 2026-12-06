"""A store's search page through the user's browser only when the user opted it in.

Through the real `offers` front door and the real connected browser (grant, catalog search
route, identity withholding, hourly ledger). The fake public reader refuses the stores a
test names and fails the test if it is ever asked for amazon.com; the fake extension side
answers a read command only after checking it is the expected search address, and fails the
test on any read it did not expect. Each store in three states: not configured, configured
in `[[connected_shops]]` without the opt-in, and opted in through `[connected_offers_search]`.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.support.reply_service import installed_replies

from hearth.config import Settings, hearth_home
from hearth.connected_browser import quota
from hearth.connected_browser.protocol import Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.daemon import offer_products
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.mcp.server import server
from hearth.models import BlockInfo, Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.products.contracts import ProductPage
from hearth.policy.gate import PolicyGate

AT = datetime(2026, 11, 26, tzinfo=UTC)
WALMART, AMAZON, TARGET = (
    "https://www.walmart.com",
    "https://www.amazon.com",
    "https://www.target.com",
)
ASKED = {"kind": "product", "model": "Sony WH-1000XM6", "features": ["black"]}
SEARCH = {
    WALMART: f"{WALMART}/search?q=Sony+WH-1000XM6+black",
    AMAZON: f"{AMAZON}/s?k=Sony+WH-1000XM6+black",
    TARGET: f"{TARGET}/s?searchTerm=Sony+WH-1000XM6+black",
}
NAMES = {WALMART: "Walmart", AMAZON: "Amazon", TARGET: "Target"}
# Synthetic account details: none may reach the reply.
NAME, CITY, ZIP = "Alex Example", "Exampletown", "00000"
PAGES = {
    SEARCH[WALMART]: """<title>Search</title><main><div data-item-id="123">
        <a href="/ip/sony-wh-1000xm6/123?classType=REGULAR">
        <span data-automation-id="product-title">Sony WH-1000XM6, Black — Brand New</span></a>
        <span data-automation-id="product-price">$348.00</span>
        <span data-automation-id="badgeTagComponent">Free shipping, arrives tomorrow</span>
        </div></main>""",
    SEARCH[AMAZON]: f"""<title>Amazon.com : sony</title><header>
        <div id="glow-ingress-block">Deliver to {NAME} - {CITY} {ZIP}</div></header><main>
        <div data-component-type="s-search-result"><a href="/Sony-WH1000XM6/dp/B0F1XM6BLK">
        <h2>Sony WH-1000XM6 Wireless Noise Canceling Headphones, Black — Brand New</h2></a>
        <span class="a-price"><span class="a-offscreen">$329.99</span></span>
        <span data-cy="delivery-block">Deliver to {NAME} - {CITY} {ZIP}</span></div></main>""",
    SEARCH[TARGET]: """<title>Search</title><main><div data-test="product-grid-card">
        <a href="/p/sony-wh-1000xm6/-/A-12345678">
        <h2>Sony WH-1000XM6 Headphones - Black — Brand New</h2></a>
        <span data-test="product-price">$349.99</span></div></main>""",
}
HINT = "can be read through the owner's browser once set up for product-call searches"


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check opt-in, quota and account text. The 3 s publisher gap is real
    time in products/service.py and daemon/offer_reads.py, and a fresh event loop treats
    "never started" as time 0, so the first read of each store waits out that gap."""
    monkeypatch.setattr("hearth.offers.products.service._SPACING_S", 0.0)
    monkeypatch.setattr("hearth.daemon.offer_reads._SPACING_S", 0.0)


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
    monkeypatch: pytest.MonkeyPatch,
    shops: list[dict[str, Any]],
    opted: tuple[str, ...] = (),
    refused: tuple[str, ...] = (),
) -> tuple[ConnectedBrowser, str]:
    settings = Settings(
        connected_shops=shops,
        connected_offers_search={"origins": list(opted)},
        connected_browser={"allow_mcp": True},
    )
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
    assert await _reads(browser, session) == []  # no read the test did not expect
    return str(reply.content[0].text)


def _spent(origin: str) -> int:
    return quota.counts(hearth_home() / "connected-reads.sqlite3").get(quota.origin_key(origin), 0)


# Each store's public result: Walmart and Target refuse; Amazon is never asked publicly.
REFUSED = {WALMART: ("walmart.com",), TARGET: ("target.com",), AMAZON: ()}
# The shop configured instead in the "not configured" state; its public page reads fine.
OTHER = {WALMART: TARGET, TARGET: WALMART, AMAZON: WALMART}


@pytest.mark.slow
@pytest.mark.parametrize("store", [WALMART, AMAZON, TARGET])
async def test_a_store_is_read_through_the_owners_browser_only_when_opted_in(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    name, refused = NAMES[store], REFUSED[store]
    # Not configured: no read; a refused store gets the hint, Amazon is not mentioned.
    browser, session = _owner(monkeypatch, [{"origin": OTHER[store]}], refused=refused)
    first = (await _call(browser, session)).splitlines()[0]
    assert (first.count(f"{name} {HINT}") == 1) is (store != AMAZON)
    assert store != AMAZON or "Amazon" not in first
    # Configured without the opt-in: no read, the hint once.
    browser, session = _owner(monkeypatch, [{"origin": store}], refused=refused)
    first = (await _call(browser, session)).splitlines()[0]
    assert first.count(f"{name} {HINT} ([connected_offers_search], docs/CONNECTED_BROWSER.md") == 1
    assert _spent(store) == 0
    # Opted in: the search page through the user's browser, marked, one hourly slot.
    browser, session = _owner(monkeypatch, [{"origin": store}], opted=(store,), refused=refused)
    text = await _call(browser, session, SEARCH[store])
    assert f"at {name}, through the owner's browser" in text and HINT not in text
    assert f"Sources · {name}, through the owner's browser, 1 offers, 1 for this product" in text
    assert "stores read" not in text.splitlines()[0]  # read, though the public reader refused
    assert not any(word in text for word in (NAME, CITY, ZIP, "Deliver to"))
    assert _spent(store) == 1


@pytest.mark.slow
async def test_the_hourly_allowance_bounds_the_owners_searches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shops = [{"origin": WALMART, "automatic_reads_per_hour": 2}]
    browser, session = _owner(monkeypatch, shops, opted=(WALMART,), refused=("walmart.com",))
    text = await _call(browser, session, SEARCH[WALMART])
    assert "1. $348.00 at Walmart, through the owner's browser · new · free shipping" in text
    await _call(browser, session, SEARCH[WALMART])  # a second call in the hour spends a slot
    assert _spent(WALMART) == 2
    # The allowance is used up: said, and no read reaches the user's browser.
    first = (await _call(browser, session)).splitlines()[0]
    assert "5 of 6 stores read; Walmart: refused (perimeterx check), and its hourly" in first
    assert "allowance of reads through the owner's browser is used up" in first
    assert _spent(WALMART) == 2


async def test_amazon_rows_and_notes_never_carry_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser, session = _owner(monkeypatch, [{"origin": AMAZON}], opted=(AMAZON,))
    text = await _call(browser, session, SEARCH[AMAZON])
    expected = (
        "1. $329.99 at Amazon, through the owner's browser · new · seller not stated"
        f" · <{AMAZON}/dp/B0F1XM6BLK>"
    )
    assert expected in text
    assert "Amazon read through the owner's browser, which answers for the account's" in text
    assert not any(word in text for word in (NAME, CITY, ZIP, "Deliver to"))
