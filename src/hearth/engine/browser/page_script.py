"""Run a script in the page's own world without telling Chrome that a person has just clicked.

Playwright marks every script it runs, and every look at the page, as a person's gesture. For the
next five seconds Chrome then lets the page open pop-ups, and on macOS a pop-up brings the hidden
Chrome in front of the person's own windows. So no reader calls `page.evaluate` and its kin.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from playwright.async_api import CDPSession, Error, Page
from playwright.async_api import TimeoutError as BrowserTimeout

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.snapshot.direct_line import open_session

log = logging.getLogger(__name__)

# What Chrome says when the page left while the script ran.
_LEFT = ("Cannot find context", "Execution context was destroyed", "navigated or closed")
PAGE_LEFT = "Page.evaluate: Execution context was destroyed"

# A selector's first match, in open shadow roots too, as Playwright finds it.
_FIND = """const find = (root, selector) => {
        const found = root.querySelector(selector);
        if (found) return found;
        for (const host of root.querySelectorAll('*')) {
            const inner = host.shadowRoot && find(host.shadowRoot, selector);
            if (inner) return inner;
        }
        return null;
    };"""
_PRESENT = "selector => {" + _FIND + " return !!find(document, selector); }"
_VISIBLE = (
    "selector => {" + _FIND + " const found = find(document, selector);"
    " return !!found && found.getClientRects().length > 0"
    " && found.checkVisibility({checkVisibilityCSS: true}); }"
)

# For work that only Playwright can do, such as pictures: the page opens nothing after this.
SHUT = """() => {
    const nothing = () => null;
    window.open = nothing;
    HTMLFormElement.prototype.submit = HTMLFormElement.prototype.requestSubmit = nothing;
    addEventListener('click', event => {
        if (!event.isTrusted) event.preventDefault();
    }, true);
}"""


@asynccontextmanager
async def page_session(page: Page) -> AsyncIterator[CDPSession]:
    session = await open_session(page)
    try:
        yield session
    finally:
        try:
            await session.detach()
        except Error as exc:
            label = browser_error_label(exc)
            log.debug("Reader session already closed (%s)", label)


def left(error: Error) -> bool:
    return any(sign in str(error) for sign in _LEFT)


async def _call(session: CDPSession, function: str, args: tuple[object, ...]) -> Any:
    given = ", ".join(json.dumps(arg) for arg in args)
    try:
        reply = await session.send(
            "Runtime.evaluate",
            {
                "expression": f"({function})({given})",
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
    except Error as exc:
        if left(exc):
            raise Error(PAGE_LEFT) from exc
        raise
    if details := reply.get("exceptionDetails"):
        message = details.get("exception", {}).get("description") or details["text"]
        raise Error(f"Page.evaluate: {message}")
    return reply["result"].get("value")


async def run(page: Page, function: str, *args: object) -> Any:
    async with page_session(page) as session:
        return await _call(session, function, args)


async def until(page: Page, condition: str, *args: object, every_s: float) -> None:
    """Wait until the function returns something true, on the next page too after a navigation."""
    async with page_session(page) as session:
        while True:
            try:
                if await _call(session, condition, args):
                    return
            except Error as exc:
                if not left(exc):
                    raise
            await asyncio.sleep(every_s)


async def until_present(page: Page, selector: str, *, visible: bool = False) -> None:
    await until(page, _VISIBLE if visible else _PRESENT, selector, every_s=0.1)


async def wait_for_selector(page: Page, selector: str, seconds: float) -> None:
    """Wait for the element a caller named, as Playwright's `wait_for_selector` does."""
    try:
        async with asyncio.timeout(seconds):
            await until_present(page, selector)
    except TimeoutError:
        raise BrowserTimeout(f"Page.wait_for_selector: Timeout {seconds:.1f} s exceeded") from None
    except Error as exc:
        if "is not a valid selector" not in str(exc):
            raise
        # Playwright also takes selectors of its own, such as text=Ready.
        await page.wait_for_selector(selector, timeout=seconds * 1000, state="attached")
