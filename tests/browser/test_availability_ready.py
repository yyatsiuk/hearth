"""The public reader can finish a travel search in its original background tab."""

import time

import pytest

from hearth.availability.ready import wait_for_results
from hearth.engine import Engine

pytestmark = pytest.mark.browser


async def test_pending_quotes_settle_in_the_same_tab_or_remain_partial() -> None:
    # The page is synthetic. Only the reader's route selector uses this URL.
    route = "https://www.kayak.com/flights/SFO-JFK/2027-01-15"
    async with Engine() as engine, engine.browser.page() as page:
        await page.set_content(
            '<main><div id="hiddenAlertContainer">50% complete.</div><p>USD 999</p></main>'
            "<script>setTimeout(() => {"
            "document.querySelector('#hiddenAlertContainer').textContent='Results ready.';"
            "document.querySelector('p').textContent='USD 100';}, 650)</script>"
        )
        await wait_for_results(page, route, time.monotonic() + 8)
        assert await page.locator("p").text_content() == "USD 100"
        await page.locator("#hiddenAlertContainer").evaluate("el => el.textContent='Loading'")
        await wait_for_results(page, route, time.monotonic() + 4.2)
        assert await page.locator("#hiddenAlertContainer").text_content() == "Loading"
