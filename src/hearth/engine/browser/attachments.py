"""Finish cancelled browser-wide CDP attachments without closing another read's Chrome."""

import asyncio
import logging

from playwright.async_api import CDPSession

from hearth.engine.browser import driver as browser

log = logging.getLogger(__name__)


async def _detach(opening: asyncio.Task[CDPSession]) -> None:
    session = await opening
    await session.detach()


class PendingAttachments:
    def __init__(self) -> None:
        self._pending: dict[asyncio.Task[None], asyncio.Task[CDPSession] | None] = {}
        self._closed = False

    async def discard(self, opening: asyncio.Task[CDPSession]) -> None:
        # Chrome may already own a session whose handle is still in transit. The
        # engine keeps the continuation alive even after the page read returns.
        cleanup = asyncio.create_task(_detach(opening))
        self._pending[cleanup] = opening
        cleanup.add_done_callback(self._finished)
        if self._closed:
            self._cancel_unresolved(cleanup)
        await asyncio.wait({cleanup}, timeout=browser._CLOSE_TIMEOUT_S)
        if self._closed and not cleanup.done():
            cleanup.cancel()

    def _finished(self, cleanup: asyncio.Task[None]) -> None:
        opening = self._pending.pop(cleanup)
        if not cleanup.cancelled() and (error := cleanup.exception()) is not None:
            if opening is None:  # Its unresolved handle was already reported at shutdown.
                log.debug("Cancelled CDP attachment ended during shutdown", exc_info=error)
            else:
                log.warning("Could not clean up cancelled CDP attachment", exc_info=error)

    def _cancel_unresolved(self, cleanup: asyncio.Task[None]) -> None:
        opening = self._pending[cleanup]
        if opening is not None and not opening.done():
            log.warning("CDP attachment still unresolved at engine shutdown")
            self._pending[cleanup] = None
            opening.cancel()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = tuple(self._pending)
        for cleanup in tasks:
            self._cancel_unresolved(cleanup)
        if tasks:
            try:
                await asyncio.wait(tasks, timeout=browser._CLOSE_TIMEOUT_S)
            finally:
                for cleanup in tasks:
                    if not cleanup.done():
                        cleanup.cancel()
