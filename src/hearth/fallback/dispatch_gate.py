"""Cross-process handoff from a paid-call queue to acknowledged HTTP dispatch."""

import asyncio
import fcntl
import logging
import os
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, closing
from pathlib import Path

logger = logging.getLogger(__name__)
_INTERVAL_S = 7.5


class DispatchGateError(RuntimeError):
    """The durable dispatch handoff is unavailable."""


class DispatchGate:
    def __init__(
        self,
        path: Path,
        connect: Callable[[], sqlite3.Connection],
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._path, self._connect, self._clock, self._sleep = path, connect, clock, sleep
        self._token = uuid.uuid4().hex
        self._descriptor: int | None = None
        self._ack_lock = asyncio.Lock()

    async def _acquire(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._descriptor = descriptor
                    return
                except BlockingIOError:
                    await asyncio.sleep(0.01)
        except BaseException:
            os.close(descriptor)
            raise

    async def _run[T](self, operation: Callable[[], T]) -> T:
        task = asyncio.create_task(asyncio.to_thread(operation))
        try:
            return await asyncio.shield(task)
        except (sqlite3.Error, OSError):
            raise DispatchGateError("Dispatch accounting unavailable") from None
        except asyncio.CancelledError:
            try:
                await task
            except Exception:
                logger.warning("Cancelled fallback dispatch accounting failed")
            raise

    def _delay(self) -> float:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT next_start, pending FROM firecrawl_credit_dispatch WHERE id = 1"
            ).fetchone()
            assert row is not None
            now = self._clock()
            next_start = float(row[0])
            if row[1] is not None:
                # Holding the OS lock proves the previous unacknowledged owner has exited.
                next_start = max(next_start, now + _INTERVAL_S)
                connection.execute(
                    "UPDATE firecrawl_credit_dispatch "
                    "SET next_start = ?, pending = NULL WHERE id = 1",
                    (next_start,),
                )
            if next_start > now:
                return next_start - now
            connection.execute(
                "UPDATE firecrawl_credit_dispatch SET pending = ? WHERE id = 1", (self._token,)
            )
            return 0

    def _record_start(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE firecrawl_credit_dispatch "
                "SET next_start = MAX(next_start, ?), pending = NULL WHERE id = 1 AND pending = ?",
                (self._clock() + _INTERVAL_S, self._token),
            )

    async def started(self) -> None:
        async with self._ack_lock:
            if self._descriptor is None:
                return
            try:
                await self._run(self._record_start)
            finally:
                descriptor = self._descriptor
                self._descriptor = None
                try:
                    os.close(descriptor)
                except OSError:
                    raise DispatchGateError("Dispatch accounting unavailable") from None

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[Callable[[], Awaitable[None]]]:
        try:
            await self._acquire()
        except OSError:
            raise DispatchGateError("Dispatch accounting unavailable") from None
        try:
            while delay := await self._run(self._delay):
                await self._sleep(delay)
            yield self.started
        finally:
            # A missing transport trace or cancellation uses a conservative exit-time ack.
            await self.started()
