"""Small asynchronous DevTools transport; one receiver, correlated commands."""

import asyncio
import json
import logging
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

log = logging.getLogger(__name__)
type Message = dict[str, Any]


class CDP:
    def __init__(self) -> None:
        self.events: asyncio.Queue[Message] = asyncio.Queue()
        self._pending: dict[int, asyncio.Future[Message]] = {}
        self._serial = 0
        self._socket: ClientConnection | None = None
        self._reader: asyncio.Task[None] | None = None

    async def open(self, socket_url: str) -> None:
        # The endpoint belongs to our local Chrome; never use an ambient HTTP proxy.
        self._socket = await connect(
            socket_url,
            proxy=None,
            open_timeout=10,
            close_timeout=2,
            max_size=32 * 1024 * 1024,
            ping_interval=None,
            compression=None,
        )
        self._reader = asyncio.create_task(self._receive())

    async def _receive(self) -> None:
        assert self._socket is not None
        try:
            async for raw in self._socket:
                message = json.loads(raw)
                if "id" not in message:
                    self.events.put_nowait(message)
                elif (future := self._pending.get(message["id"])) and not future.done():
                    if "error" in message:
                        future.set_exception(RuntimeError(message["error"]["message"]))
                    else:
                        future.set_result(message["result"])
        except (ValueError, OSError, KeyError, TypeError, WebSocketException) as exc:
            log.debug("DevTools stream ended (%s)", type(exc).__name__)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Browser DevTools stream closed"))

    async def send(
        self, method: str, params: Message | None = None, session_id: str | None = None
    ) -> Message:
        if self._reader is None or self._reader.done() or self._socket is None:
            raise ConnectionError("Browser DevTools stream closed")
        self._serial += 1
        serial = self._serial
        message = {"id": serial, "method": method, "params": params or {}}
        if session_id is not None:
            message["sessionId"] = session_id
        future: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        self._pending[serial] = future
        try:
            await self._socket.send(json.dumps(message))
            return await future
        except WebSocketException as exc:
            raise ConnectionError("Browser DevTools stream closed") from exc
        finally:
            del self._pending[serial]
            if future.done() and not future.cancelled():
                future.exception()

    async def close(self) -> None:
        if self._socket is not None:
            try:
                async with asyncio.timeout(2):
                    await self.send("Browser.close")
            except (OSError, RuntimeError, TimeoutError) as exc:
                log.debug("Chrome close acknowledgement unavailable (%s)", type(exc).__name__)
            await self._socket.close()
        if self._reader is not None:
            await self._reader
