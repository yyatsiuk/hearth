"""Read the page that came instead when the one being read replaces itself.

docs/DESIGN.md section 5, Pages that replace themselves. A reload or a second navigation
ends the script world the reader works in. That is no network fault.
"""

import logging
import time
from collections.abc import Awaitable, Callable

from playwright.async_api import Error, Page

from hearth.egress.errors import PAGE_RELOADING

log = logging.getLogger(__name__)

# A check can reload itself and then send the browser on to the page: two replacements
# (measured 2026-12-26). The same bound as browser recovery's settle restarts.
RESTARTS = 2


class PageKeptReloading(Error):
    """Every observation met a replaced document."""


async def observe_replaced[T](
    page: Page,
    observe: Callable[[], Awaitable[T]],
    deadline: Callable[[], float],
    status: Callable[[], int | None],
) -> T:
    restarts = 0
    while True:
        try:
            return await observe()
        except Error as exc:
            # A client-side navigation can replace the DOM during settling (CSDN eval).
            if "Execution context was destroyed" not in str(exc):
                raise
            if restarts >= RESTARTS or time.monotonic() >= deadline():
                last = status()
                said = f" (last response HTTP {last})" if last else ""
                raise PageKeptReloading(f"{PAGE_RELOADING}{said}") from exc
        restarts += 1
        log.debug("Document navigated while being read; observing the replacement")
        await page.wait_for_load_state(
            "domcontentloaded", timeout=max(1, (deadline() - time.monotonic()) * 1000)
        )
