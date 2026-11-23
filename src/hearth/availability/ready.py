"""Wait for the result list in the same public tab, within the scrape deadline."""

import logging
import time
from urllib.parse import urlsplit

from playwright.async_api import Page
from playwright.async_api import TimeoutError as BrowserTimeout

log = logging.getLogger(__name__)

_READY = """() => {
    const status = document.querySelector('#hiddenAlertContainer')?.textContent || '';
    return !/\\b\\d{1,2}% complete|\\bLoading\\b|\\b0 partners\\b/i.test(status);
}"""


async def wait_for_results(page: Page, url: str, deadline: float, *, public: bool = True) -> None:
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
    remaining = min(12.0, deadline - time.monotonic() - 4.0)
    if remaining <= 0:
        return
    try:
        handle = await page.wait_for_function(condition, polling=300, timeout=remaining * 1000)
        await handle.dispose()
    except BrowserTimeout:
        # Keep the snapshot; the caller labels its pending status and withholds every price.
        log.debug("Travel results still loading at snapshot time")
