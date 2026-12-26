"""Read an invented puzzle page once after its cached block gets a newer human pass."""

from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest
from playwright.async_api import BrowserContext, Page

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.page_read import OpenPage
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.browser.passes import Pass, PassStore, StoredCookie
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.tools.caller import replying
from tests.support.shop_page import URL, reading
from tests.unit.test_machine_policy import public_dns

HOST = "example-forum.com"
PUZZLE = "<title>Captcha Interception</title><footer>© Example</footer>"


@pytest.mark.parametrize(
    ("url", "cookie"),
    [
        (URL, StoredCookie("fixture", "invented", HOST, path="/item")),
        (URL.replace("https:", "http:"), StoredCookie("fixture", "invented", HOST, secure=True)),
        (URL.replace(HOST, f"shop.{HOST}"), StoredCookie("fixture", "invented", HOST)),
    ],
    ids=["different-path", "https-only", "host-only"],
)
async def test_puzzle_keeps_a_pass_outside_its_cookie_scope(url: str, cookie: StoredCookie) -> None:
    store = create_autospec(PassStore, instance=True, spec_set=True)
    now = datetime.now(UTC).timestamp()
    item = Pass(HOST, (HOST,), now, now, now + 3600, (cookie,))
    wall = reading(PUZZLE, url=url)
    result = await PassUse(store).settle(AsyncMock(spec=BrowserContext), (item,), url, wall)
    store.remove.assert_not_called()
    assert result == wall


@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "rejected"])
async def test_read_with_a_pass_after_a_cached_puzzle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, accepted: bool
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    options = ScrapeOptions(browser_http=False, browser_recovery=False)
    await cache.put(URL, options, reading(PUZZLE))
    now = datetime.now(UTC).timestamp()
    cookie = StoredCookie("fixture_pass", "invented", HOST, path="/items", secure=True)
    item = Pass(HOST, (HOST,), now, now, now + 3600, (cookie,))
    store = create_autospec(PassStore, instance=True, spec_set=True)
    store.created_after.side_effect = lambda host, when: host == HOST and item.created > when
    store.for_host.side_effect = lambda host: (item,) if host == HOST else ()
    context = AsyncMock(spec=BrowserContext)
    context.cookies.return_value = [cookie.to_browser()]
    page = Mock(spec=Page, context=context)
    calls: list[str] = []

    async def read_page(
        opened: OpenPage,
        *,
        public: bool,
        observed: object | None,
        settle_settings: object,
        before_snapshot: object,
    ) -> ScrapeResult:
        calls.append(opened.url)
        assert not public
        assert observed is None
        context.add_cookies.assert_awaited_once_with([cookie.to_browser()])
        return ScrapeResult(reading("<main>The lamp is in stock.</main>" if accepted else PUZZLE))

    gate = PolicyGate(Settings(), resolver=public_dns)
    async with Engine(cache=cache, gate=gate, passes=store, unlock_available=True) as engine:
        monkeypatch.setattr(engine.browser, "page", lambda *, proxy: nullcontext(page))
        monkeypatch.setattr(
            "hearth.engine.browser.reader.BrowserFetch", lambda *a, **kw: nullcontext(Mock())
        )
        monkeypatch.setattr("hearth.engine.browser.reader.read_page", read_page)
        result = await engine.scrape(URL, options)
        assert calls == [URL] and not result.cached
        if accepted:
            assert result.ok and "The lamp is in stock." in result.markdown
            store.refresh.assert_called_once_with(item, [cookie.to_browser()])
            store.remove.assert_not_called()
            return
        assert result.block and result.block.kind == "verification_widget"
        store.remove.assert_called_once_with(HOST, item.created)
        for source, instruction in (("cli", "Run"), ("mcp", "Ask the user to run")):
            # The command is named where the connection does not list the unlock tool.
            with replying(source, "scrape", "small"):
                assert render_document(result).splitlines()[-1] == (
                    f"Next step: The pass for {HOST} did not get through and was removed. "
                    f"{instruction} `hearth unlock {URL}` again, then retry once."
                )

        # A stricter machine rule also governs the already cached rejection, even if
        # someone has since saved a replacement pass. It must not prompt or reread.
        (tmp_path / "machine-policy.toml").write_text(
            '[[policy]]\nhost="example-forum.com"\nretry_on_block=false\n', encoding="utf-8"
        )
        store.created_after.return_value = True
        store.created_after.side_effect = None
        restricted = await engine.scrape(URL, options)
        assert restricted.cached and restricted.block and restricted.block.kind == result.block.kind
        assert "hearth unlock" not in render_document(restricted)
        assert calls == [URL]
