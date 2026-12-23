"""An `evidence` call's plain requests sent before the call knows which pages it will read.

docs/DESIGN.md section 10, Asked ahead. A search waits for its slowest engine, and a page's
first wait is its site's answer. As each engine answers, the pages that would be read if the
search ended now are asked over plain HTTP: the request alone, its body kept as bytes. Nothing
is parsed and Chrome is not started, so a page the final order leaves out costs one plain
request and almost no CPU. When the order is known, a page's read takes the answer already here
or on its way instead of asking again; whatever is left over is dropped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from hearth.engine.direct.client import RawResource

# The request was not sent for a reason of hearth's own: the page's read decides for itself.
NOT_ASKED = "not_asked_ahead"


class Left(asyncio.Event):
    """Set when the host's queue lets a request go; keeps the moment."""

    at: float | None = None

    def set(self) -> None:
        if self.at is None:
            self.at = asyncio.get_running_loop().time()
        super().set()


@dataclass(slots=True)
class Ahead:
    """One request sent ahead."""

    url: str
    sent: Left = field(default_factory=Left)
    task: asyncio.Task[RawResource | str] | None = None


type Ask = Callable[[str], Ahead | None]


class AskedAhead:
    """The requests of one call, each taken by at most one read."""

    def __init__(self, ask: Ask, most: int) -> None:
        self._ask, self._most = ask, most
        self._waiting: dict[str, Ahead] = {}
        self._seen: set[str] = set()
        self.asked = self.used = 0

    def begin(self, url: str) -> bool:
        if url in self._seen or self.asked >= self._most:
            return False
        self._seen.add(url)
        if (ahead := self._ask(url)) is None:
            return False
        self._waiting[ahead.url] = ahead
        self.asked += 1
        return True

    def waiting(self, url: str) -> Ahead | None:
        return self._waiting.get(url)

    def take(self, url: str) -> Ahead | None:
        """The request already sent for this address, now this read's own."""
        ahead = self._waiting.pop(url, None)
        if ahead is not None:
            self.used += 1
        return ahead

    def drop(self) -> tuple[asyncio.Task[RawResource | str], ...]:
        """End the requests no read took; those still on their way are returned."""
        left = tuple(a.task for a in self._waiting.values() if a.task and not a.task.done())
        for task in left:
            task.cancel()
        self._waiting = {}
        return left


# Set for each page read of one `evidence` call (early_reads.py); None for every other read.
asked_ahead: ContextVar[AskedAhead | None] = ContextVar("hearth_asked_ahead", default=None)
