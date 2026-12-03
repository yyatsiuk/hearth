"""Both product readers consume the same DOMSnapshot from a synthetic Chrome page."""

import pytest
from playwright.async_api import async_playwright
from tests.support.shop_identity import ORIGIN, PATH, item, page

from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import STYLES, decode_snapshot
from hearth.models import ScrapeOptions


@pytest.mark.browser
async def test_three_body_scripts_survive_chrome_capture_and_redaction() -> None:
    url = ORIGIN + PATH
    async with async_playwright() as playwright:
        chrome = await playwright.chromium.launch(channel="chrome", headless=True)
        tab = await chrome.new_page()
        await tab.route("**/*", lambda route: route.abort())
        await tab.route(
            url, lambda route: route.fulfill(content_type="text/html", body=page(item()))
        )
        await tab.goto(url)
        session = await tab.context.new_cdp_session(tab)
        raw = await session.send("DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)})
        await chrome.close()

    public = from_snapshot(decode_snapshot(raw, url=url, http_status=200), ScrapeOptions())
    capture = Capture(
        id="fixture", url=url, final_url=url, http_status=200, snapshot=raw, incomplete=True
    )
    connected = document_from_capture(capture, ScrapeOptions(), product_page=True)
    for doc in (public, connected):
        assert doc.meta.get("product_source") == "JSON-LD"
        assert "**Price** USD 348" in doc.markdown and "**Seller** Workshop" in doc.markdown
        assert "**Availability** In stock" in doc.markdown
        assert doc.markdown.count("$348.00") == 1 and "$34800" not in doc.markdown
        assert "product_price_missing" not in doc.diagnostics.warnings
    assert "connected_browser_incomplete" in connected.diagnostics.warnings
