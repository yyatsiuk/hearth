"""The public reader can finish a travel search in its original background tab."""

import json
import time

import pytest

from hearth.engine import Engine
from hearth.engine.snapshot.model import capture
from hearth.offers.availability.google import google_state
from hearth.offers.availability.ready import wait_for_results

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


async def test_google_price_requires_a_finished_visible_card() -> None:
    label = (
        "From 219 US dollars. Nonstop flight with Example Air. Leaves First Airport at "
        "8:00 AM on Friday, January 15 and arrives at Second Airport at 4:30 PM on Friday, "
        "January 15. Total duration 5 hr 30 min. Select flight"
    )
    md = "1 result returned.\nPrices include required taxes + fees for 1 adult."
    async with Engine() as engine, engine.browser.page() as page:
        await page.set_content(
            '<button role="switch" aria-label="Track prices from X to Y departing 2027-01-15">'
            "Track</button>"
            '<div role="progressbar">Getting fares</div><ul><li>'
            f'<span role="link" aria-label="{label}">Choose</span>'
            "<span>SFO</span><span>&ndash;</span><span>JFK</span><span>$219</span></li></ul>"
        )
        assert not google_state((await capture(page, page.url)).root, md)
        await page.get_by_role("progressbar").evaluate("e => e.remove()")
        priced = google_state((await capture(page, page.url)).root, md)
        assert json.loads(priced)["cards"][0]["price"] == "219"
