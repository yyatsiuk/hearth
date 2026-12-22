"""Observe scroll-triggered loading without changing the page or its requests."""

from __future__ import annotations

import time
from urllib.parse import urlsplit

from playwright.async_api import Page, Request, Response

# Data that a page callback may render after a delay arrives in these responses. Scripts and
# stylesheets apply when they load, so any text they add is observed as growth instead.
_DATA_TYPES = frozenset({"document", "xhr", "fetch"})
GROWTH_QUIET_S = 0.6


def _asks_for_nothing(request: Request, page_url: str) -> bool:
    """A POST without a body to another site tells that site something and asks nothing.

    Such a request (Google's tag, www.manchester.ac.uk, 2026-12-22) never ended and held the
    read until the 4 s cap of its scroll pass.
    """
    # A body Chrome does not report (a blob) still has its type.
    if request.method != "POST" or request.post_data_buffer or "content-type" in request.headers:
        return False
    # Two labels: under a suffix like ac.uk other sites count as the page's own, and are waited for.
    ours, theirs = (
        (urlsplit(url).hostname or "").split(".")[-2:] for url in (page_url, request.url)
    )
    return ours != theirs


def carries_data(request: Request, response: Response) -> bool:
    """False only when a response certainly delivers nothing a callback could render."""
    if request.resource_type not in _DATA_TYPES or request.method == "HEAD":
        return False
    # 204/205 have no body; an explicit zero length is empty (beacon and analytics replies).
    return response.status not in {204, 205} and response.headers.get("content-length") != "0"


class ScrollActivity:
    def __init__(self, page: Page, length: int, height: int) -> None:
        self.page = page
        self.length = length
        self.height = height
        self.active = False
        # True once scrolling caused any tracked request, growth or placeholder section.
        self.stirred = False
        self.requests: frozenset[Request] = frozenset()
        self.empty: frozenset[Request] = frozenset()
        self.quiet_since = time.monotonic()
        self.request_finished_at: float | None = None
        self.section_observed_at: float | None = None

    def __enter__(self) -> ScrollActivity:
        self.page.on("request", self._started)
        self.page.on("response", self._responded)
        self.page.on("requestfinished", self._finished)
        self.page.on("requestfailed", self._finished)
        return self

    def __exit__(self, *exc: object) -> None:
        self.page.remove_listener("request", self._started)
        self.page.remove_listener("response", self._responded)
        self.page.remove_listener("requestfinished", self._finished)
        self.page.remove_listener("requestfailed", self._finished)

    def _responded(self, response: Response) -> None:
        request = response.request
        if request in self.requests and not carries_data(request, response):
            self.empty |= {request}

    def _started(self, request: Request) -> None:
        # Asset and beacon traffic should not hold text settling (FastAPI/Redis docs evals).
        # Resources still load normally; layout and text changes are observed separately.
        if request.resource_type not in {"document", "stylesheet", "script", "xhr", "fetch"}:
            return
        # Tailwind docs prefetch future routes during scroll without changing current content.
        if request.headers.get("next-router-prefetch") == "1":
            return
        if _asks_for_nothing(request, self.page.url):
            return
        self.requests |= {request}
        self.stirred = True

    def _finished(self, request: Request) -> None:
        if request in self.requests:
            self.requests -= {request}
            if request in self.empty:
                # A script, stylesheet or empty reply gives a callback nothing to render later.
                self.empty -= {request}
            else:
                # Unknown and failed responses keep the conservative response grace.
                self.request_finished_at = time.monotonic()

    @property
    def pending_data(self) -> bool:
        """A scroll-triggered request can still deliver data to the page."""
        return any(
            request.resource_type in _DATA_TYPES and request.method != "HEAD"
            for request in self.requests - self.empty
        )

    @property
    def inert(self) -> bool:
        """The page made no request and changed no text or height while it was scrolled."""
        return not self.stirred

    def pending(self, length: int, height: int, empty_sections: bool) -> bool:
        now = time.monotonic()
        if empty_sections and self.section_observed_at is None:
            self.section_observed_at = now
        # One 1.3 s grace covers 1.2 s lazy timers without renewing for decorative empty sections.
        section_pending = (
            empty_sections
            and self.section_observed_at is not None
            and now - self.section_observed_at < 1.3
        )
        self.active |= length > self.length or height > self.height or section_pending
        if (length, height) != (self.length, self.height):
            self.quiet_since = now
        self.stirred |= (
            self.active or empty_sections or (length, height) != (self.length, self.height)
        )
        self.length, self.height = length, height
        # Response callbacks and delayed article sections need time to render.
        response_pending = (
            self.request_finished_at is not None and now - self.request_finished_at < 0.6
        )
        return (
            bool(self.requests)
            or response_pending
            or section_pending
            or (self.active and now - self.quiet_since < GROWTH_QUIET_S)
        )
