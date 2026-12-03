"""A gzip or deflate HTTP body, decoded in bounded pieces (docs/DESIGN.md section 5).

hearth's plain requests ask for `Accept-Encoding: identity`, and a server that compresses
anyway used to have its answer refused: on a local server that always answers gzip, a
scrape of a JSON endpoint and of a CSV file failed with "Encoded HTTP responses are
refused" (2026-11-30). Such a body is now decoded at most 64 KiB at a time, so the reader's
own size cap stops a body that would pass it before more of it is expanded. Any other
encoding is still refused. zstandard is a dependency (snapshots), but its streaming decoder
returns all of one input chunk's output at once, so a few kilobytes could expand without a
bound; zstd stays refused, and brotli has no decoder here.
"""

import zlib
from collections.abc import Iterator, Mapping

import httpx

REFUSED = "Encoded HTTP responses are refused"
PIECE = 64 * 1024
_GZIP_BITS = 16 + zlib.MAX_WBITS
_GZIP_MAGIC = b"\x1f\x8b"


def body_encoding(headers: Mapping[str, str]) -> str:
    """The body's encoding: identity, gzip or deflate. Any other is refused."""
    value = headers.get("content-encoding", "identity").strip().lower()
    if value in {"", "identity"}:
        return "identity"
    if value in {"gzip", "x-gzip"}:
        return "gzip"
    if value == "deflate":
        return "deflate"
    raise httpx.DecodingError(REFUSED)


class Inflate:
    """One body's decoder. Each piece it yields holds at most `PIECE` bytes."""

    def __init__(self, encoding: str) -> None:
        self._gzip = encoding == "gzip"
        self._d = zlib.decompressobj(_GZIP_BITS if self._gzip else zlib.MAX_WBITS)
        self._started = False
        self._ended = False

    def pieces(self, data: bytes) -> Iterator[bytes]:
        while data and not self._ended:
            if self._d.eof:
                if not (self._gzip and data.startswith(_GZIP_MAGIC)):
                    self._ended = True  # bytes after the stream are ignored, as HTTPX does
                    return
                self._d = zlib.decompressobj(_GZIP_BITS)  # another member (RFC 1952)
            try:
                piece = self._d.decompress(data, PIECE)
            except zlib.error as exc:
                if self._gzip or self._started:
                    raise httpx.DecodingError("Compressed HTTP response is corrupt") from exc
                # Some servers send deflate without its zlib wrapper; HTTPX reads both.
                self._d, self._started = zlib.decompressobj(-zlib.MAX_WBITS), True
                continue
            self._started = True
            if piece:
                yield piece
            data = self._d.unconsumed_tail or (self._d.unused_data if self._d.eof else b"")

    def finish(self) -> None:
        """Refuse a body whose compressed stream stopped before its end."""
        if not (self._ended or self._d.eof):
            raise httpx.DecodingError("Compressed HTTP response ended early")
