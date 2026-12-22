"""Interfaces the engine depends on but does not implement.

The engine takes these as constructor arguments. Every production entry point defaults
to SQLite cache and host policy with pacing. Unit tests may inject explicit test doubles.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from hearth.config.egress import RouteName
from hearth.models import Document, Frozen, ScrapeOptions


class Admission(Frozen):
    """The gatekeeper's verdict on one URL."""

    allowed: bool
    reason: str | None = None
    # DNS alone prevented admission. A stored redirect needs no network connection.
    dns_unavailable: bool = False
    # False when the host's policy forbids a second attempt after a blocked response.
    retry_on_block: bool = True
    fallback: bool = True
    egress: RouteName = "direct"


def _not_timed() -> None:
    """A lease nothing times keeps its place until it ends."""


@dataclass(frozen=True)
class DispatchLease:
    """A normal capacity lease plus acknowledgment of network handoff."""

    admission: Admission
    acknowledge: Callable[[], Coroutine[None, None, None]]
    # A caller that sees response headers calls expect_reply before sending and answered
    # when they arrive; silence in between stops holding the host (policy/gate.py).
    expect_reply: Callable[[], None] = _not_timed
    answered: Callable[[], None] = _not_timed


class Gatekeeper(Protocol):
    """Host policy: deny rules, the private-network guard, pacing and concurrency."""

    def address_allowed(self, ip: str) -> bool:
        """Check a response's remote IP against the private-network policy, without DNS."""
        ...

    def slot(self, url: str) -> AbstractAsyncContextManager[Admission]:
        """Validate the URL, then wait for the host's pacing and concurrency slot.

        The slot is held for the duration of the ``async with`` block. When the URL is
        denied the block is entered immediately with ``allowed=False``.
        """
        ...

    async def allows(self, url: str) -> Admission:
        """Validate only, without pacing. Used for redirect targets."""
        ...


class ScrapeEngine(Protocol):
    """What the service layer needs from the engine."""

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        """Fetch one URL. Expected failures come back as a Document, never as an exception."""
        ...

    async def close(self) -> None:
        """Release the browser and any open connections."""
        ...


class DocumentCache(Protocol):
    """Stores finished documents keyed by URL and the options that change the output."""

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        """Return a stored document that is fresh enough for these options, or None."""
        ...

    async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
        """Store a document. Implementations decide what is cacheable and for how long."""
        ...
