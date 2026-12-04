"""Keep one deadline from receipt through rendering, and cancel when the peer leaves."""

import asyncio
import logging
from collections.abc import Callable, Coroutine

from fastapi import HTTPException, Request

from hearth.connected_browser.service import connected_timeout
from hearth.daemon.evidence import _disconnected
from hearth.models import READ_WALL_S, BlockInfo, Document
from hearth.reading.pages import failed_document
from hearth.reading.steps import finish_read, stop_task_steps
from hearth.reading.timing import ReadTiming, timeout_step, timing_scope

log = logging.getLogger(__name__)


async def bounded[T](
    request: Request,
    url: str,
    seconds: float | None,
    read: Callable[[], Coroutine[object, object, T]],
    expired: Callable[[Document], T],
    unwinding: set[asyncio.Task[object]],
    *,
    connected: bool,
) -> T:
    # The installed tool renders a raw read. Its outer call already watches the same peer.
    if timing_scope.get() is not None:
        return await read()
    loop = asyncio.get_running_loop()
    received: float = request.state.received
    deadline = received + (seconds or READ_WALL_S)
    timing = ReadTiming(call_deadline=deadline)
    if (left := deadline - loop.time()) > 0:
        token = timing_scope.set(timing)
        try:
            task = asyncio.create_task(read())
        finally:
            timing_scope.reset(token)
        gone = asyncio.create_task(_disconnected(request))
        try:
            done, _ = await asyncio.wait(
                {task, gone}, timeout=left, return_when=asyncio.FIRST_COMPLETED
            )
            if task in done:
                return task.result()
            if gone in done:
                gone.result()
                raise HTTPException(499, "Caller disconnected")
        finally:
            gone.cancel()
            if not task.done():
                stop_task_steps(task)
                if not task.cancelling():
                    task.cancel()
                # Keep ownership through the shielded browser close. Shutdown joins the task.
                unwinding.add(task)
                task.add_done_callback(unwinding.discard)
                task.add_done_callback(_closed)
            await asyncio.gather(gone, return_exceptions=True)
    document = connected_timeout(url) if connected else _public_timeout(url, timing)
    return expired(finish_read(document, int((loop.time() - received) * 1000), {}))


def _public_timeout(url: str, timing: ReadTiming) -> Document:
    block = timing.queue_timeout() or BlockInfo(
        kind="timeout",
        evidence=timing.describe_timeout("Read timed out"),
        suggestion=timeout_step(timing),
    )
    return failed_document(url, block.evidence, block)


def _closed(task: asyncio.Task[object]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.warning("Read failed during cleanup (%s)", type(exc).__name__)
