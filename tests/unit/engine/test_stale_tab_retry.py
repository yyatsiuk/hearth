"""A vanished page or CDP session gets one fresh browser attempt."""

import pytest
from playwright.async_api import Error

from hearth.egress.errors import browser_target_gone
from hearth.engine import Engine
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page

URL = "https://example.test/read"
MISSING_PAGE = "BrowserContext.new_cdp_session: page: no object with guid page@1234"
MISSING_SESSION = (
    "CDPSession.detach: Protocol error (Target.detachFromTarget): No session with given id"
)


@pytest.mark.parametrize("error", [MISSING_PAGE, MISSING_SESSION])
@pytest.mark.parametrize("failures", [1, 2])
async def test_gone_tab(monkeypatch: pytest.MonkeyPatch, error: str, failures: int) -> None:
    attempts = 0

    async def read(*args: object, **kwargs: object) -> ScrapeResult:
        nonlocal attempts
        attempts += 1
        if attempts <= failures:
            raise Error(error)
        return ScrapeResult(page(URL))

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        install_browser_read(monkeypatch, engine, read)
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=False, fallback=False))
    assert attempts == 2
    if failures == 1:
        assert doc.ok and doc.markdown == page(URL).markdown
    else:
        assert doc.block and doc.block.kind == "browser_closed"
        assert "network" not in doc.block.suggestion.lower()


@pytest.mark.parametrize("error", ["net::ERR_ABORTED", "net::ERR_NAME_NOT_RESOLVED"])
async def test_navigation_errors_are_not_retried(
    monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    attempts = 0

    async def read(*args: object, **kwargs: object) -> ScrapeResult:
        nonlocal attempts
        attempts += 1
        raise Error(f"Page.goto: {error} at https://crashed.example/")

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        install_browser_read(monkeypatch, engine, read)
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=False, fallback=False))
    assert attempts == 1 and not doc.ok


def test_network_error_in_a_close_reason_is_not_a_stale_tab() -> None:
    assert not browser_target_gone("Page.goto: Page has been closed: net::ERR_ABORTED")
