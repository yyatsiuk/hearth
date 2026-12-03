"""Complete asynchronous teardown when a caller is cancelled."""

import asyncio
from collections.abc import Coroutine


async def finish_cleanup(cleanup: Coroutine[object, object, object]) -> None:
    """Finish teardown even if the caller is cancelled repeatedly."""
    task = asyncio.create_task(cleanup)
    cancellation: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancellation = exc
    task.result()
    if cancellation:
        raise cancellation
