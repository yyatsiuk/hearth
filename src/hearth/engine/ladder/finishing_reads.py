"""Reads that finish a page behind an early reply (docs/DESIGN.md section 5, Early answers).

Such a read keeps the tab, the host place and the deadline it had, and stores its reading as any
read does. Nobody is handed that reading here: a caller that asks for the same page waits for the
read to end and then looks in the cache, as any later caller would, so the cache's own rules
decide what it may have. A read somebody waits for comes first: when it needs the tab or the
host's place, the oldest finishing read gives it up at once.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Literal
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from hearth.models import Document
from hearth.reading.early_answer import EarlyAnswer, ReadKey
from hearth.request_context import optional

log = logging.getLogger(__name__)


class Places(asyncio.Semaphore):
    """Tabs of Chrome, or of one host in it; `wanted` is called when a read finds none free."""

    def __init__(self, value: int, wanted: Callable[[], None]) -> None:
        super().__init__(value)
        self._wanted = wanted
        self.waiting = 0

    async def acquire(self) -> Literal[True]:
        if optional.get() or not self.locked():
            return await super().acquire()
        self.waiting += 1
        try:
            self._wanted()
            return await super().acquire()
        finally:
            self.waiting -= 1


@dataclass(eq=False, slots=True)
class _Finishing:
    slot: EarlyAnswer
    task: asyncio.Task[Document]
    hosts: frozenset[str]


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".")


class FinishingReads:
    def __init__(self, max_tabs: int, host_wanted: Callable[[str], bool]) -> None:
        self.tabs = Places(max_tabs, self.tab_wanted)
        self._rooms: WeakValueDictionary[str, Places] = WeakValueDictionary()
        self._host_wanted = host_wanted
        self._reads: list[_Finishing] = []  # oldest first
        self._closed = False

    def __len__(self) -> int:
        return len(self._reads)

    def go_on(self, slot: EarlyAnswer, task: asyncio.Task[Document]) -> None:
        """The reply has left with `slot`'s reading; `task` finishes the page behind it."""
        slot.replied = True
        shown = slot.offered.result()
        read = _Finishing(slot, task, frozenset({_host(shown.url), _host(shown.final_url)}))
        self._reads.append(read)
        task.add_done_callback(lambda _: self._ended(read))
        if self._closed:
            self._end(read, "closing")
        elif self.tabs.waiting:
            self.tab_wanted()
        elif any(map(self._wanted_at, read.hosts)):
            self._end(read, "its host's place was wanted")

    def room(self, host: str, places: int) -> Places:
        """The tabs one host may hold at once (engine/browser/queue.py)."""
        room = self._rooms[host] = Places(places, partial(self.host_wanted, host))
        return room

    def _wanted_at(self, host: str) -> bool:
        room = self._rooms.get(host)
        return self._host_wanted(host) or (room is not None and room.waiting > 0)

    def running(self, key: ReadKey | None) -> asyncio.Task[Document] | None:
        return next((r.task for r in self._reads if key is not None and r.slot.key == key), None)

    def tab_wanted(self) -> None:
        self._give_up(lambda read: True, "its tab was wanted")

    def host_wanted(self, host: str) -> None:
        self._give_up(lambda read: host in read.hosts, "its host's place was wanted")

    def _give_up(self, held: Callable[[_Finishing], bool], why: str) -> None:
        # One read that is already ending makes room for one caller; the next caller ends another.
        for read in self._reads:
            if read.slot.tab and not read.task.cancelling() and held(read):
                self._end(read, why)
                return

    def _end(self, read: _Finishing, why: str) -> None:
        log.info("A page behind an early answer was left unfinished: %s", why)
        read.task.cancel()

    def _ended(self, read: _Finishing) -> None:
        self._reads.remove(read)
        if not read.task.cancelled() and (exc := read.task.exception()) is not None:
            log.warning("A page behind an early answer failed (%s)", type(exc).__name__)

    async def close(self) -> None:
        """End every finishing read and wait until it has given its tab back."""
        self._closed = True
        tasks = [read.task for read in self._reads]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
