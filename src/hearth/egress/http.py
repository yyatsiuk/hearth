"""Refuse content encoding before HTTPX can decode an unbounded response."""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

MAX_HTTP_BYTES = 2 * 1024 * 1024
MAX_SERVICE_BYTES = 64 * 1024 * 1024
# Request extension naming per-request body rules; removed before the request leaves.
BODY_RULES = "hearth.body_rules"


@dataclass(frozen=True)
class BodyRules:
    """Per-request rules: a wire byte limit, and whether a gzip-encoded body is accepted.

    A gzip body is passed through still compressed (read it with `aiter_raw`); the caller
    decompresses it under its own cap. Every other encoding is still refused.
    """

    limit: int
    gzip: bool = False


class LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, limit: int) -> None:
        self._stream, self._limit = stream, limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        length = 0
        async for chunk in self._stream:
            length += len(chunk)
            if length > self._limit:
                raise httpx.DecodingError("Response exceeds the byte limit")
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class BoundedTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport: httpx.AsyncBaseTransport, limit: int = MAX_HTTP_BYTES) -> None:
        self._transport, self._limit = transport, limit

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        extensions = dict(request.extensions)
        rules = extensions.pop(BODY_RULES, None)
        if not isinstance(rules, BodyRules):
            rules = BodyRules(self._limit)
        headers = httpx.Headers(request.headers)
        headers["Accept-Encoding"] = "gzip" if rules.gzip else "identity"
        outgoing = httpx.Request(
            request.method,
            request.url,
            headers=headers,
            stream=request.stream,
            extensions=extensions,
        )
        response = await self._transport.handle_async_request(outgoing)
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding != "identity" and not (rules.gzip and encoding in ("gzip", "x-gzip")):
            await response.aclose()
            raise httpx.DecodingError("Encoded HTTP responses are refused", request=request)
        assert isinstance(response.stream, httpx.AsyncByteStream)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=LimitedStream(response.stream, rules.limit),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._transport.aclose()
