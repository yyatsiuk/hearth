import sys
import time
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from hearth.config import BrowserSettings, Settings, SettleSettings
from hearth.engine import Engine
from hearth.engine.browser.chrome import discover_chrome
from hearth.engine.browser.settle import settle
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import capture
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

sys.path.insert(0, str(Path(__file__).parents[1]))
from support.site_server import Handler, fixture_site
from support.warm_read import read_warm

pytestmark = pytest.mark.browser


async def test_shared_worker_cannot_fetch_denied_endpoint() -> None:
    class Gate(PolicyGate):
        async def allows(self, url: str) -> Admission:
            return Admission(allowed="/denied-worker" not in url, reason="Denied worker URL")

    with fixture_site() as root:
        Handler.hits.clear()
        async with Engine(gate=Gate()) as engine:
            doc = await engine.scrape(root + "shared-worker")
    assert doc.status == "ok", doc.error
    assert "/denied-worker" not in Handler.hits
    assert doc.diagnostics.closed_child_targets >= 1


async def test_shared_worker_initial_script_never_bypasses_gate() -> None:
    class Gate(PolicyGate):
        async def allows(self, url: str) -> Admission:
            return Admission(
                allowed=not url.endswith("/shared-worker.js"), reason="Denied worker script"
            )

    with fixture_site() as root:
        Handler.hits.clear()
        async with Engine(gate=Gate()) as engine:
            doc = await engine.scrape(root + "shared-worker")
    assert doc.status == "ok", doc.error
    assert "/shared-worker.js" not in Handler.hits
    assert "/denied-worker" not in Handler.hits


@pytest.mark.parametrize("path", ["peer-final", "peer-redirect", "peer-download"])
async def test_browser_rejects_actual_private_peer_and_redirects(path: str) -> None:
    class Gate(PolicyGate):
        def address_allowed(self, ip: str) -> bool:
            return ip not in {"127.0.0.1", "::1"}

    with fixture_site() as root:
        Handler.hits.clear()
        async with Engine(gate=Gate()) as engine:
            doc = await engine.scrape(root + path)
    assert doc.status == "error", doc.markdown
    assert doc.block and doc.block.kind == "private_address"
    assert not doc.markdown
    if path == "peer-redirect":
        assert "/peer-final" not in Handler.hits


async def test_headless_launch_keeps_sandbox_and_default_pointer() -> None:
    async with async_playwright() as playwright:
        chrome = discover_chrome(None, Path(playwright.chromium.executable_path))
    async with (
        Engine(Settings(browser=BrowserSettings(mode="headless", chrome_app=chrome))) as engine,
        engine.browser.page() as page,
    ):
        session = await page.context.browser.new_browser_cdp_session()
        args = (await session.send("Browser.getBrowserCommandLine"))["arguments"]
        await session.detach()
    assert "--enable-automation" in args
    assert "--no-sandbox" not in args
    assert not any(arg.startswith("--blink-settings=") for arg in args)


async def test_content_visibility_auto_preserves_offscreen_prose() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await engine.scrape(root + "offscreen", ScrapeOptions(mode="full"))
    assert doc.status == "ok", doc.error
    assert "Offscreen content remains readable without a layout box." in doc.markdown
    assert "Hidden trap" not in doc.markdown
    assert "Nested hidden trap" not in doc.markdown
    assert "Stylesheet hidden trap" not in doc.markdown


async def test_cross_origin_frame_text_is_preserved() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await engine.scrape(root + "cross-frame")
    assert doc.status == "ok", doc.error
    assert "Cross-origin prose survives." in doc.markdown


async def test_visible_loader_waits_for_report_after_populated_shell() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await engine.scrape(root + "loading-shell")
    assert doc.status == "ok", doc.error
    assert "The article arrived after the chrome shell settled." in doc.markdown


async def test_hidden_loader_preserves_short_static_fast_path() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await read_warm(engine, root + "static-hidden-loader")
    assert doc.status == "ok", doc.error
    assert "Already readable without waiting for hidden UI." in doc.markdown
    assert doc.diagnostics.settle_ms < 500


async def test_empty_main_waits_through_unlabelled_second_loading_stage() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await engine.scrape(root + "staged-loading-shell")
    assert doc.status == "ok", doc.error
    assert "Article content follows both loading stages." in doc.markdown


async def test_visible_text_in_contents_wrapper_preserves_fast_path() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await read_warm(engine, root + "static-contents-wrapper")
    assert doc.status == "ok", doc.error
    assert "Static prose can render through a wrapper" in doc.markdown
    assert doc.diagnostics.settle_ms < 500


async def test_hidden_main_does_not_delay_visible_static_content() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            doc = await read_warm(engine, root + "static-hidden-main")
    assert doc.status == "ok", doc.error
    assert "The hidden responsive container is not a pending article." in doc.markdown
    assert doc.diagnostics.settle_ms < 500


async def test_client_navigation_does_not_settle_before_delayed_body_arrives() -> None:
    with fixture_site() as root:
        async with Engine() as engine, engine.browser.page() as page:
            await page.goto(root + "navigate-to-delayed-body", wait_until="domcontentloaded")
            await page.wait_for_url(root + "slow-parsing-head", wait_until="commit")
            assert await page.evaluate("document.body === null")
            settled = await settle(page, SettleSettings(), deadline=time.monotonic() + 10)
            snapshot = await capture(page, root + "slow-parsing-head")
            doc = from_snapshot(snapshot, ScrapeOptions(), settled.elapsed_ms)
    assert doc.status == "ok", doc.error
    assert "The body arrived after an incomplete head-only document." in doc.markdown
