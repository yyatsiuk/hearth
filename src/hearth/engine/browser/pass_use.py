"""Carry stored passes into a scrape's throwaway context, and keep them current after it."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, cast
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Error

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.browser.passes import Pass, PassStore
from hearth.engine.detect.checks import passable, stale_pass
from hearth.models import Document
from hearth.request_context import current_job

log = logging.getLogger(__name__)


class PassUse:
    def __init__(self, store: PassStore | None) -> None:
        self.store = store

    def _active(self) -> PassStore | None:
        # Evals must be reproducible: they never read or write passes, whatever the engine.
        return None if current_job.get() == "eval" else self.store

    async def apply(self, context: BrowserContext, url: str) -> tuple[Pass, ...]:
        """Add matching passes' cookies to a fresh context before its first navigation.

        Chrome then sends each cookie only where its own domain, path and secure rules allow.
        """
        store, host = self._active(), urlsplit(url).hostname
        if store is None or not host:
            return ()
        used = await asyncio.to_thread(store.for_host, host)
        if not used:
            return ()
        cookies = [cookie.to_browser() for item in used for cookie in item.cookies]
        try:
            # StoredCookie.to_browser builds Playwright's SetCookieParam shape.
            await context.add_cookies(cast(Any, cookies))
        except Error as exc:
            # Playwright's message can quote the cookie it refused.
            label = browser_error_label(exc)
            log.warning({"operation": "passes", "event": "apply_failed", "reason": label})
            return ()
        return used

    async def settle(
        self, context: BrowserContext, used: tuple[Pass, ...], url: str, document: Document
    ) -> Document:
        """Refresh passes after a read that worked; drop them when the check came back."""
        store = self._active()
        if store is None or not used:
            return document
        if document.ok:
            try:
                cookies = await context.cookies()
            except Error as exc:
                label = browser_error_label(exc)
                log.warning({"operation": "passes", "event": "refresh_failed", "reason": label})
                return document
            for item in used:
                await asyncio.to_thread(store.refresh, item, cookies)
            return document
        if not passable(document):
            return document  # a rate limit or an outage says nothing about the pass
        final = document.final_url or url
        # Chrome can carry a pass in the context without sending a cookie to this page.
        stale = tuple(item for item in used if item.sent_to(final))
        for item in stale:
            await asyncio.to_thread(store.remove, item.site, item.created)
        return stale_pass(document, stale[0].site) if stale else document

    async def newer_than(self, url: str, when: datetime) -> bool:
        """A pass for this URL's site was made after ``when`` (a cached block predates it)."""
        store, host = self._active(), urlsplit(url).hostname
        if store is None or not host:
            return False
        return await asyncio.to_thread(store.created_after, host, when.timestamp())
