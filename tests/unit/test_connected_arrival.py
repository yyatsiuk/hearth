"""A refused page just after a start: the person's Chrome is still reconnecting."""

import asyncio

import pytest

from hearth.config import Settings
from hearth.connected_browser import arrival
from hearth.connected_browser.after_check import UNAVAILABLE, AfterCheck
from hearth.connected_browser.protocol import Hello, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import page
from tests.support.platform import needs_connected_browser

pytestmark = needs_connected_browser
URL = "https://shop.example/product/one"


def refused() -> Document:
    return page(URL, text="").model_copy(
        update={
            "status": "blocked",
            "http_status": 403,
            "markdown": "",
            "block": BlockInfo(kind="http_403", evidence="HTTP 403", suggestion=""),
        }
    )


async def answer(
    monkeypatch: pytest.MonkeyPatch, *, arrives: float | None, age: float, chrome: str = "1@1"
) -> tuple[str, str, float]:
    """The warning, the text and the seconds of one refused read."""
    monkeypatch.setattr(arrival, "_since_start", lambda: age)
    monkeypatch.setattr(arrival, "installation_state", lambda _paths: "staged")
    monkeypatch.setattr(arrival, "chrome_instance", lambda _stage: chrome)
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        return page(url, text="The lamp, in stock.").model_copy(
            update={"tier": "connected_browser"}
        )

    monkeypatch.setattr(browser, "scrape", read)

    async def connect() -> None:
        if arrives is not None:
            await asyncio.sleep(arrives)
            session = browser.connect(Hello(version=1, connected=True), keepalive_profile=True)
            await browser.event(session, SiteAccess(type="site_access", all_hosts=True))

    loop = asyncio.get_running_loop()
    coming = asyncio.create_task(connect())
    began = loop.time()
    outcome = await AfterCheck(browser)(URL, ScrapeOptions(), refused(), began + 20)
    took = loop.time() - began
    coming.cancel()
    assert outcome is not None
    return outcome.warning, outcome.document.markdown if outcome.document else "", took


async def test_a_chrome_that_connects_a_moment_later_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    warning, text, took = await answer(monkeypatch, arrives=0.4, age=3)
    assert not warning and "in stock" in text and 0.4 <= took < 2


async def test_no_wait_long_after_the_start_or_without_a_running_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for age, chrome in ((60.0, "1@1"), (3.0, "")):
        warning, _, took = await answer(monkeypatch, arrives=0.4, age=age, chrome=chrome)
        assert warning == UNAVAILABLE and took < 0.3


async def test_the_wait_ends_when_chrome_does_not_come(monkeypatch: pytest.MonkeyPatch) -> None:
    warning, _, took = await answer(monkeypatch, arrives=None, age=arrival.ARRIVES_S - 0.5)
    assert warning == UNAVAILABLE and 0.4 <= took < 2
