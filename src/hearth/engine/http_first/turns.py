"""The plain requests of one call to one host, one after the other.

A plain request that fails takes a start of its host, 1.0 to 1.5 s from the next in a single read,
and its page then needs a second one for Chrome. When several pages of a call share a host, each
waits for the plain reading before it, and after one that did not pass the rest go to Chrome.
Which hosts are asked at all: `HTTPFirst._reads_plain`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

# How long a page waits for the reading before it once that one had its own turn: the host's
# spacing and an answer. Past it, Chrome reads this page and those after it.
VERDICT_S = 2.5


class Turn:
    def __init__(self, before: Turn | None) -> None:
        self._before = before
        self._begun = asyncio.Event()
        self._ended = asyncio.Event()
        self.passed = False

    async def clear(self) -> bool:
        """Whether this page may be asked, once the reading before it has shown."""
        if self._before is not None:
            await self._before._begun.wait()
            try:
                async with asyncio.timeout(VERDICT_S):
                    await self._before._ended.wait()
            except TimeoutError:
                return False
            if not self._before.passed:
                return False
        self._begun.set()
        return True

    def end(self) -> None:
        self._begun.set()
        self._ended.set()


class PlainTurns:
    """One host's turns in one call, in the order its pages come to ask."""

    def __init__(self) -> None:
        self._last: Turn | None = None

    @asynccontextmanager
    async def take(self) -> AsyncIterator[Turn]:
        turn = self._last = Turn(self._last)
        try:
            yield turn
        finally:
            turn.end()


# Set for a page of a call with another page of its host in the same call (search/deep.py).
plain_turns: ContextVar[PlainTurns | None] = ContextVar("hearth_plain_turns", default=None)
