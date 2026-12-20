"""The settle sample runs on a document that has no body yet (docs/DESIGN.md 5, settle).

A check page that reloads itself is sampled while its next document has no body. The sample
must return a reading then, not throw: a throw ended browser recovery of a Cloudflare check
on a page it used to pass (2026-12-19, after the wait-notice line was added).
"""

import pytest
from playwright.async_api import async_playwright

from hearth.engine.browser.settle import _SAMPLE

pytestmark = pytest.mark.browser

NO_BODY = (
    "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg'><text>Please wait</text></svg>"
)


@pytest.mark.parametrize("mode", ["main", "full"])
async def test_a_document_without_a_body_is_sampled(mode: str) -> None:
    async with async_playwright() as playwright:
        chrome = await playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = await chrome.new_page()
            await page.goto(NO_BODY)
            assert await page.evaluate("document.body === null")
            reading = await page.evaluate(_SAMPLE, mode)
        finally:
            await chrome.close()
    assert reading["pending"] is True
