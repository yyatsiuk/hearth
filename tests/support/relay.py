"""A relay on this machine that can swallow every message while both sides stay connected.

A side that leaves is still noticed by the other, as on a line without a relay.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator


class Relay:
    def __init__(self, port: int) -> None:
        self._to = port
        self._silent = False
        self.port = 0
        self._writers: list[asyncio.StreamWriter] = []

    def silence(self) -> None:
        self._silent = True

    async def _pass(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                if not self._silent:
                    writer.write(data)
                    await writer.drain()
        writer.close()

    async def _joined(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        onward, back = await asyncio.open_connection("127.0.0.1", self._to)
        self._writers += [writer, back]
        await asyncio.gather(self._pass(reader, back), self._pass(onward, writer))

    @contextlib.asynccontextmanager
    async def serve(self) -> AsyncIterator[None]:
        server = await asyncio.start_server(self._joined, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield
        finally:
            for writer in self._writers:
                writer.close()
            server.close()
