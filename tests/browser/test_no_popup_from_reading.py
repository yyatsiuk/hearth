"""Nothing hearth runs in a page may let the page open a pop-up.

On macOS a pop-up brings hearth's hidden Chrome in front of the person's own windows. The Chrome
here has no window, so the test cannot do that either.
"""

import re
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest
from playwright.async_api import Page, async_playwright

from hearth.engine.browser import page_script
from hearth.engine.browser.diagrams import svg_labels
from hearth.engine.browser.shots import capture_shots
from hearth.engine.ladder.refusal_exit import shows_refusal

pytestmark = pytest.mark.browser

# A page that tries again and again, as an advertisement does, and counts the tries.
_PUSHY = """<main><h1>Garden notes</h1><p>Soil and rain.</p></main>
<a id="tab" target="_blank" href="about:blank">more</a>
<script>window.tries = 0; setInterval(() => {
  window.tries++; window.open('about:blank');
  document.querySelector('#tab').click(); }, 20)</script>"""


@pytest.fixture
async def page() -> AsyncIterator[Page]:
    async with async_playwright() as playwright:
        # Playwright alone turns Chrome's pop-up blocker off; hearth's own launch does not.
        chrome = await playwright.chromium.launch(
            channel="chrome", headless=True, ignore_default_args=["--disable-popup-blocking"]
        )
        page = await (await chrome.new_context()).new_page()
        await page.goto("data:text/html," + re.sub(r"\s+", " ", _PUSHY).replace("#", "%23"))
        yield page
        await chrome.close()


async def _labels(page: Page, _home: Path) -> object:
    return await svg_labels(page, page.url, 500)


async def _refusal(page: Page, _home: Path) -> object:
    return await shows_refusal(page, (403, {}))


async def _present(page: Page, _home: Path) -> object:
    return await page_script.wait_for_selector(page, "#tab", 2)


async def _pictures(page: Page, home: Path) -> object:
    shots = await capture_shots(page, "https://example.com/garden", home, 10)
    assert shots
    return shots


@pytest.mark.parametrize("read", [_labels, _refusal, _present, _pictures])
async def test_a_pushy_page_opens_nothing_while_it_is_read(
    page: Page, tmp_path: Path, read: Callable[[Page, Path], Awaitable[object]]
) -> None:
    before = await page_script.run(page, "() => window.tries")
    await read(page, tmp_path)
    await page.wait_for_timeout(300)
    assert await page_script.run(page, "() => window.tries") > before
    assert len(page.context.pages) == 1


async def test_the_page_would_open_one_after_a_script_of_playwrights(page: Page) -> None:
    await page.evaluate("1")
    await page.wait_for_timeout(300)
    assert len(page.context.pages) > 1


async def test_waiting_goes_on_over_a_navigation_and_finds_shadow_content(page: Page) -> None:
    late = (
        "<div id=host></div><script>setTimeout(() => { host.attachShadow({mode: 'open'})"
        ".innerHTML = '<b class=late>ready</b>'}, 200)</script>"
    )
    await page.context.route(
        "**/*", lambda route: route.fulfill(body=late, content_type="text/html")
    )
    await page_script.run(
        page, "url => { setTimeout(() => { location = url; }, 150); }", "http://example.com/next"
    )
    await page_script.wait_for_selector(page, "b.late", 5)


async def test_a_missing_element_ends_with_playwrights_timeout(page: Page) -> None:
    with pytest.raises(page_script.BrowserTimeout):
        await page_script.wait_for_selector(page, "#never", 0.3)
