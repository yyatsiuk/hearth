"""Bound both origin headers and decoded bytes inside libcurl's native callbacks."""

from collections.abc import Callable

from hearth.engine.direct.client import PDF_CAP, TEXT_CAP, size_cap
from hearth.policy.throttle import asks_to_wait
from hearth.reading.timing import Gathered


class HeadersComplete(Exception):
    """A redirect or rate limit needs no body and must stop immediately."""


class HeaderBody:
    def __init__(
        self,
        max_bytes: int | None = None,
        on_headers: Callable[[int, dict[str, str]], None] | None = None,
        url: str = "",
    ) -> None:
        self._url = url
        self.status = 0
        self.headers: dict[str, str] = {}
        self.body = Gathered()
        self._header_bytes = 0
        self._headers_done = False
        self._max_bytes, self._on_headers = max_bytes, on_headers
        self._cap = max_bytes or TEXT_CAP

    def header(self, line: bytes) -> int:
        self._header_bytes += len(line)
        if self._header_bytes > 64 * 1024:
            raise ValueError("Response headers exceed 64 KiB")
        if self._headers_done:
            return len(line)  # HTTP/2 trailers cannot replace origin status or policy headers.
        if line.startswith(b"HTTP/"):
            self.status = int(line.split(b" ", 2)[1])
            self.headers.clear()
        elif line.strip():
            key, value = line.decode("iso-8859-1").split(":", 1)
            key = key.strip().lower()
            self.headers[key] = value.strip()
        elif self.status >= 200:
            self._headers_done = True
            if self._on_headers:
                self._on_headers(self.status, self.headers)
            if self._max_bytes is None:
                self._cap = size_cap(
                    self.headers.get("content-type", ""),
                    self._url,
                    self.headers.get("content-disposition", ""),
                )
            # A rate limit or a redirect needs no body; a 2xx is read whatever its headers.
            if asks_to_wait(self.status, self.headers.get("retry-after"), self.headers) or (
                300 <= self.status < 400 and "location" in self.headers
            ):
                raise HeadersComplete
        return len(line)

    def content(self, chunk: bytes) -> int:
        if not self.body and self._max_bytes is None and chunk.lstrip().startswith(b"%PDF-"):
            self._cap = PDF_CAP
        if len(self.body) + len(chunk) > self._cap:
            raise ValueError(f"Response exceeds size cap of {self._cap} bytes")
        self.body.extend(chunk)
        return len(chunk)
