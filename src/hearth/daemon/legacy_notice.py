"""One upgrade note for a legacy MCP process when its raw reply has a warning slot."""

import asyncio
import socket
import struct
import sys
import time
from typing import Any

from fastapi import Request
from uvicorn.protocols.http.h11_impl import H11Protocol

from hearth.models import Document, SearchResponse

_NOTICE = "This session started before the last hearth update; restart for the new reply format."
_PEER_PID = "hearth.peer_pid"


def _peer_pid(transport: asyncio.Transport) -> int | None:
    peer = transport.get_extra_info("socket")
    if peer is None or peer.family != socket.AF_UNIX:
        return None
    try:
        if sys.platform == "darwin":
            # sys/un.h: SOL_LOCAL=0, LOCAL_PEERPID=2. Python 3.12 does not export them.
            pid = peer.getsockopt(0, 2)
        elif sys.platform == "linux":
            credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            pid, _, _ = struct.unpack("=iII", credentials)
        else:
            return None
    except OSError:
        return None
    return pid if pid > 0 else None


def peer_identity(request: Request) -> tuple[int | None, float]:
    return request.scope.get(_PEER_PID), request.scope.get("hearth.connected_at", 0.0)


class LocalHTTP(H11Protocol):
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        super().connection_made(transport)
        pid = _peer_pid(transport)
        if pid is None:
            return
        connected = time.time()
        application = self.app

        async def identify(scope: dict[str, Any], receive: Any, send: Any) -> None:
            # ASGI's client address is None for a Unix socket. Do not trust an HTTP header.
            scope[_PEER_PID] = pid
            scope["hearth.connected_at"] = connected
            await application(scope, receive, send)

        self.app = identify


class LegacyNotices:
    def __init__(self) -> None:
        self._shown: set[int] = set()

    def _claim(self, request: Request, source: str) -> bool:
        pid = request.scope.get(_PEER_PID)
        if source != "mcp" or pid is None or pid in self._shown:
            return False
        self._shown.add(pid)
        return True

    def document(self, doc: Document, request: Request, source: str) -> Document:
        if not doc.ok or not self._claim(request, source):
            return doc
        diagnostics = doc.diagnostics.model_copy(
            update={"warnings": (_NOTICE, *doc.diagnostics.warnings)}
        )
        return doc.model_copy(update={"diagnostics": diagnostics})

    def search(self, result: SearchResponse, request: Request, source: str) -> SearchResponse:
        if not self._claim(request, source):
            return result
        return result.model_copy(update={"warnings": (_NOTICE, *result.warnings)})
