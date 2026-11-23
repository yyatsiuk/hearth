"""Keep batch navigations queued for one host outside the shared Chrome pool."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from weakref import WeakValueDictionary

from hearth.request_budget import current_budget


class BrowserQueue:
    def __init__(self) -> None:
        self._starts: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @asynccontextmanager
    async def turn(self, host: str) -> AsyncIterator[Callable[[], None]]:
        # One page can wait inside Chrome for its first host admission. Once that page
        # has a network slot, the next may start setting up, even while the site replies.
        lock = self._starts.get(host)
        if lock is None:
            lock = asyncio.Lock()
            self._starts[host] = lock
        budget = current_budget.get()
        with budget.reader_queue() if budget else nullcontext():
            await lock.acquire()
        held = True

        def release() -> None:
            nonlocal held
            if held:
                held = False
                lock.release()

        try:
            yield release
        finally:
            release()
