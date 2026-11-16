"""A request-local authorization callback for plaintext origin writes through the bridge."""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import copy_context

DISPATCH_HEADER = "Proxy-Hearth-Dispatch"
type BeforeOrigin = Callable[[], Awaitable[None]]


class OriginDispatch:
    def __init__(self, url: str, callback: BeforeOrigin) -> None:
        self.url, self._callback = url, callback
        self._active = True
        self._task: asyncio.Task[None] | None = None
        self._context = copy_context()
        self.error: BaseException | None = None

    async def authorize(self) -> bool:
        if not self._active:
            return False
        self._task = asyncio.create_task(self._invoke(), context=self._context)
        try:
            await self._task
            return self._active
        except Exception as exc:
            self.error = exc
            return False
        finally:
            self._task = None

    async def _invoke(self) -> None:
        await self._callback()

    def close(self) -> None:
        self._active = False
        if self._task is not None:
            self._task.cancel()

    def check(self) -> None:
        if self.error is not None:
            raise self.error
