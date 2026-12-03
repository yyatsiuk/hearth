"""Wait for the result list in the same public tab, within the scrape deadline."""

import asyncio
import logging
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from playwright.async_api import Page
from playwright.async_api import TimeoutError as BrowserTimeout

from hearth.offers.availability.query import same_search
from hearth.offers.availability.responses import OfferResponses

if TYPE_CHECKING:
    from hearth.registry import SessionReading

log = logging.getLogger(__name__)
_ANNOUNCED = (
    "() => document.querySelector('#hiddenAlertContainer')?.textContent.trim() === 'Results ready.'"
)

_READY = """() => {
    const status = document.querySelector('#hiddenAlertContainer')?.textContent || '';
    return !/\\b\\d{1,2}% complete|\\bLoading\\b|\\b0 partners\\b/i.test(status);
}"""


async def wait_for_results(
    page: Page,
    url: str,
    deadline: float,
    *,
    public: bool = True,
    readings: tuple["SessionReading", ...] = (),
) -> None:
    if not public:
        return
    parts = urlsplit(url)
    if parts.netloc == "www.kayak.com" and parts.path.startswith(("/flights/", "/cars/")):
        condition = _READY
    elif parts.netloc == "www.eurostar.com" and parts.path == "/search/uk-en":
        condition = (
            "() => !!document.querySelector('[data-testid=search-results-outbound-journey-price]')"
        )
    else:
        return
    remaining = deadline - time.monotonic() - 4.0
    if remaining <= 0:
        return
    try:
        flights = next(
            (r for r in readings if isinstance(r, OfferResponses) and r.kind == "flights"), None
        )
        async with asyncio.timeout(remaining):
            if flights is None:
                await _wait_dom(page, condition)
            elif same_search(page.url, url):
                # A completed poll can precede or outlive the screen reader's announcement.
                ready = asyncio.create_task(_wait_dom(page, _ANNOUNCED))
                poll = asyncio.create_task(_wait_for_cards(page, url, flights))
                try:
                    done, _ = await asyncio.wait((ready, poll), return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in (ready, poll):
                        task.cancel()
                    await asyncio.gather(ready, poll, return_exceptions=True)
    except (BrowserTimeout, TimeoutError):
        # Keep the snapshot; the caller labels its pending status and withholds every price.
        log.debug("Travel results still loading at snapshot time")


async def _wait_dom(page: Page, condition: str) -> None:
    handle = await page.wait_for_function(condition, polling=300, timeout=0)
    await handle.dispose()


async def _wait_for_cards(page: Page, url: str, flights: OfferResponses) -> None:
    if not await flights.wait_for_flight_poll(url):
        return
    selector = (
        '[role="gridcell"][id^="ffdg_"]'
        if urlsplit(url).path.endswith("-flexible-3days")
        else '[aria-label^="Result item "] a[href]'
    )
    await page.locator(selector).first.wait_for(state="visible", timeout=0)
