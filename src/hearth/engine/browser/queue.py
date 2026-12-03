"""Keep batch navigations queued for one host outside the shared Chrome pool."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field

from hearth.policy.host_order import Waiter, bypasses, next_turn
from hearth.reading.request_budget import current_budget
from hearth.request_context import host_place


@dataclass(eq=False)
class _Host:
    holder: Waiter | None = None
    waiting: list[Waiter] = field(default_factory=list)
    wakes: dict[Waiter, asyncio.Future[None]] = field(default_factory=dict)

    def wake(self) -> None:
        for future in self.wakes.values():
            if not future.done():
                future.set_result(None)


class BrowserQueue:
    def __init__(self) -> None:
        self._hosts: dict[str, _Host] = {}

    @asynccontextmanager
    async def turn(self, host: str) -> AsyncIterator[Callable[[], None]]:
        # One page can wait inside Chrome for its first host admission. Once that page
        # has a network slot, the next may start setting up, even while the site replies.
        # Pages of one evidence call take turns in rank order, and a better-ranked page sets
        # up beside a lower-ranked one of its call that holds the turn (host_order.py).
        state = self._hosts.setdefault(host, _Host())
        me = Waiter(place=host_place.get())
        budget = current_budget.get()
        held = False

        def release() -> None:
            nonlocal held
            if held:
                held = False
                state.holder = None
                state.wake()
            if self._hosts.get(host) is state and state.holder is None and not state.waiting:
                del self._hosts[host]

        try:
            with budget.reader_queue() if budget else nullcontext():
                held = await self._take(state, me)
            yield release
        finally:
            release()

    @staticmethod
    async def _take(state: _Host, me: Waiter) -> bool:
        """Wait for the host's turn; False when `me` sets up beside its holder instead."""
        state.waiting.append(me)
        try:
            while True:
                if bypasses(me, state.holder):
                    return False
                if state.holder is None and next_turn(state.waiting) is me:
                    state.holder = me
                    return True
                state.wakes[me] = asyncio.get_running_loop().create_future()
                try:
                    await state.wakes[me]
                finally:
                    del state.wakes[me]
        finally:
            state.waiting.remove(me)
            state.wake()
