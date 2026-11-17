"""The one visible Chrome window of `hearth unlock`: opened on a URL, then only watched.

It runs in its own short-lived Chrome instance, never the daemon's hidden one. macOS hides,
shows and activates whole applications, not single windows: showing a window of the hidden
instance would put every page being read at the same time on screen.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Error, Page, Request, Response, Route

from hearth.config import BrowserSettings
from hearth.engine.browser import ChromeManager
from hearth.engine.documents import from_snapshot
from hearth.engine.snapshot import capture
from hearth.models import Document, ScrapeOptions
from hearth.ports import Gatekeeper

log = logging.getLogger(__name__)
_NAVIGATION_TIMEOUT_MS = 30_000


class ChromeWindow:
    """Looks at the page without scrolling, clicking or typing: the person works in it."""

    def __init__(self, page: Page, url: str, pid: int | None = None) -> None:
        self.page = page
        self.url = url
        self.pid = pid
        self._response: Response | None = None
        self._closed = False
        page.on("response", self._on_response)
        page.on("close", lambda _: self._set_closed())
        page.context.on("close", lambda _: self._set_closed())

    def _set_closed(self) -> None:
        self._closed = True

    def _on_response(self, response: Response) -> None:
        # A passed check reloads the page; its new response replaces the challenge's headers.
        if response.request.is_navigation_request() and response.frame == self.page.main_frame:
            self._response = response

    @property
    def closed(self) -> bool:
        browser = self.page.context.browser
        return (
            self._closed
            or self.page.is_closed()
            or (browser is not None and not browser.is_connected())
        )

    @property
    def final_url(self) -> str:
        return self.page.url

    async def open(self) -> None:
        try:
            await self.page.goto(self.url, wait_until="commit", timeout=_NAVIGATION_TIMEOUT_MS)
        except Error as exc:
            if "interrupted by another navigation" not in str(exc):
                raise
        await self.page.bring_to_front()

    async def look(self) -> Document | None:
        """Classify the page as it is now; None when it cannot be read at this moment."""
        if self.closed:
            return None
        try:
            snapshot = await capture(self.page, self.url, self._response)
        except (Error, KeyError, ValueError) as exc:
            # The page is between documents (a check reloading it), or was just closed.
            log.debug("Unlock look skipped (%s)", type(exc).__name__)
            return None
        return await asyncio.to_thread(from_snapshot, snapshot, ScrapeOptions(), None)

    async def cookies(self) -> list[dict[str, Any]]:
        return [dict(cookie) for cookie in await self.page.context.cookies()]


async def _guard(gate: Gatekeeper, route: Route, request: Request) -> None:
    """Host policy and the private-network guard apply to the person's page as to a read."""
    url = request.url
    if urlsplit(url).scheme in {"http", "https"} and not (await gate.allows(url)).allowed:
        await route.abort("blockedbyclient")
        return
    await route.continue_()


@asynccontextmanager
async def chrome_window(
    url: str, gate: Gatekeeper, settings: BrowserSettings | None = None
) -> AsyncIterator[ChromeWindow]:
    """A visible window on ``url`` in hearth's own Chrome instance, closed on exit."""
    manager = ChromeManager(settings, visible=True)
    try:
        async with manager.page() as page:
            await page.context.route("**/*", lambda route, request: _guard(gate, route, request))
            window = ChromeWindow(page, url, manager.pid)
            await window.open()
            yield window
    finally:
        await manager.close()
