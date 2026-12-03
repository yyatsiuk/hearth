"""Incremental, bounded sitemap reading: gzip layers, XML or text, cut at a cap, never whole.

A sitemap arrives as chunks of wire bytes. Each chunk passes through at most two gzip
layers (a `Content-Encoding: gzip` transfer and a `.xml.gz` file; either, both or neither),
each decompressing at most `max_bytes`, and then into a streaming XML parser or a line
reader. Only the `<loc>` values are kept, so memory is bounded by the URL cap, not the
document size. Reaching a cap stops the read and keeps what was read.
"""

import logging
import re
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, cast
from xml.etree import ElementTree

__all__ = ["Gunzip", "SitemapRead", "SitemapStream"]

logger = logging.getLogger(__name__)

SitemapKind = Literal["urlset", "index", "text", "none"]
GZIP_MAGIC = b"\x1f\x8b"
# The text format allows one URL per line, at most 2,048 characters (sitemaps.org).
MAX_LINE = 8192
# Declarations are refused: no DTD, no entity expansion (billion laughs).
UNSAFE = (b"<!DOCTYPE", b"<!ENTITY")
# The marker scan above reads ASCII bytes, so it only holds for encodings that keep ASCII
# byte-for-byte. In UTF-16 the markers are not adjacent bytes and internal entities expanded
# (706 bytes became 1,000,020 characters, x10 per nesting level). Only these are accepted.
SAFE_ENCODINGS = frozenset(
    {"utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "latin-1", "latin1"}
)
_DECLARED = re.compile(rb"""^<\?xml[^>]{0,400}?\bencoding\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_HEAD = 512


@dataclass(frozen=True)
class SitemapRead:
    """What one sitemap file gave: its kind, its URLs and why it stopped early, if it did."""

    kind: SitemapKind
    urls: tuple[str, ...] = ()
    cut: str | None = None
    wire_bytes: int = 0
    bytes: int = 0


class SitemapCut(Exception):
    """A cap was reached; the reason is kept and the URLs read so far stay valid."""


class Gunzip:
    """One gzip layer whose total output is capped; members are concatenated (RFC 1952)."""

    def __init__(self, max_bytes: int) -> None:
        self._max, self._out = max_bytes, 0
        self._d = zlib.decompressobj(wbits=31)

    def feed(self, data: bytes) -> bytes:
        parts: list[bytes] = []
        while data:
            room = self._max - self._out
            part = self._d.decompress(data, room + 1)
            self._out += len(part)
            if self._out > self._max:
                parts.append(part[: len(part) - (self._out - self._max)])
                self._out = self._max
                raise SitemapCut(f"the decompressed size cap of {_mb(self._max)}", b"".join(parts))
            parts.append(part)
            if self._d.unconsumed_tail:
                data = self._d.unconsumed_tail
            elif self._d.eof and self._d.unused_data:
                data = self._d.unused_data
                self._d = zlib.decompressobj(wbits=31)
            else:
                data = b""
        return b"".join(parts)


def _mb(size: int) -> str:
    return f"{size / 1024 / 1024:g} MB"


class _Sniffed:
    """Buffers the first two bytes to see whether a layer's output is itself gzip."""

    def __init__(self, max_bytes: int) -> None:
        self._max = max_bytes
        self._head = b""
        self.gunzip: Gunzip | None = None
        self.decided = False

    def feed(self, data: bytes) -> bytes:
        if not self.decided:
            self._head += data
            if len(self._head) < 2:
                return b""
            data, self._head, self.decided = self._head, b"", True
            if data.startswith(GZIP_MAGIC):
                self.gunzip = Gunzip(self._max)
        return self.gunzip.feed(data) if self.gunzip else data

    def flush(self) -> bytes:
        head, self._head, self.decided = self._head, b"", True
        return head


class _Locs:
    """Streams `<loc>` values out of a urlset or sitemapindex, clearing parsed elements."""

    def __init__(self) -> None:
        self._parser: ElementTree.XMLPullParser[ElementTree.Element] = ElementTree.XMLPullParser(
            events=("start", "end")
        )
        self._stack: list[str] = []
        self._root: ElementTree.Element | None = None
        self._tail = b""
        self._head: bytes | None = b""
        self.kind: SitemapKind = "none"

    def feed(self, data: bytes) -> list[str]:
        if self._head is not None:  # hold back until the XML declaration has arrived whole
            data = self._head + data
            if not self._encoding_known(data):
                self._head = data
                return []
            self._head = None
        return self._push(data)

    def _push(self, data: bytes) -> list[str]:
        window = (self._tail + data).upper()
        if any(marker in window for marker in UNSAFE):
            raise ValueError("Sitemap declares a DTD or entities")
        self._tail = window[-(max(map(len, UNSAFE)) - 1) :]
        self._parser.feed(data)
        return self._drain()

    def close(self) -> list[str]:
        found: list[str] = []
        if self._head:  # a document shorter than its own declaration
            held, self._head = self._head, None
            self._check_encoding(held)
            found = self._push(held)
        self._parser.close()
        return found + self._drain()

    def _encoding_known(self, data: bytes) -> bool:
        """True once `data` holds the whole declaration (or none); raises for an unsafe encoding."""
        if data.startswith(b"<?xml") and b"?>" not in data and len(data) < _HEAD:
            return False
        self._check_encoding(data)
        return True

    @staticmethod
    def _check_encoding(data: bytes) -> None:
        if b"\x00" in data[:4]:  # UTF-16 or UTF-32 with no byte-order mark
            raise ValueError("Sitemap is not UTF-8")
        declared = _DECLARED.match(data)
        if declared and declared.group(1).decode("ascii", "replace").lower() not in SAFE_ENCODINGS:
            raise ValueError("Sitemap declares an encoding other than UTF-8")

    def _drain(self) -> list[str]:
        found: list[str] = []
        events = cast(Iterator[tuple[str, object]], self._parser.read_events())
        for event, element in events:
            assert isinstance(element, ElementTree.Element)
            name = element.tag.rsplit("}", 1)[-1]
            if event == "start":
                if self._root is None:
                    self._root = element
                    if name not in ("urlset", "sitemapindex"):
                        raise ValueError(f"Not a sitemap: <{name}>")
                    self.kind = "index" if name == "sitemapindex" else "urlset"
                self._stack.append(name)
                continue
            self._stack.pop()
            # Only a <loc> directly inside <url> or <sitemap>; image and video locs are skipped.
            if name == "loc" and self._stack[-1:] in (["url"], ["sitemap"]) and element.text:
                found.append(element.text.strip())
            elif name in ("url", "sitemap") and self._root is not None:
                self._root.clear()
        return found


class _Lines:
    """The text sitemap format: one absolute URL per line; other lines are ignored."""

    def __init__(self) -> None:
        self._buffer = b""
        self._overlong = False

    def feed(self, data: bytes) -> list[str]:
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        found = [url for line in lines if (url := self._line(line))]
        if len(self._buffer) > MAX_LINE:
            self._buffer, self._overlong = b"", True
        return found

    def close(self) -> list[str]:
        url = self._line(self._buffer)
        self._buffer = b""
        return [url] if url else []

    def _line(self, raw: bytes) -> str | None:
        if self._overlong:
            self._overlong = False
            return None
        line = raw.decode("utf-8", errors="replace").strip()
        return line if line.startswith(("https://", "http://")) and len(line) <= MAX_LINE else None


class SitemapStream:
    """Feed wire chunks; `finish` returns the URLs and why reading stopped early, if it did."""

    def __init__(self, *, gzip_encoded: bool, max_bytes: int, max_urls: int) -> None:
        self._transfer = Gunzip(max_bytes) if gzip_encoded else None
        self._file = _Sniffed(max_bytes)
        self._max_bytes, self._max_urls = max_bytes, max_urls
        self._reader: _Locs | _Lines | None = None
        self._urls: list[str] = []
        self._wire = self._bytes = 0
        self.cut: str | None = None
        self._error: str | None = None

    @property
    def stopped(self) -> bool:
        return self.cut is not None or self._error is not None

    def feed(self, chunk: bytes) -> bool:
        """Returns False once reading should stop (a cap, or a body that is not a sitemap)."""
        if self.stopped:
            return False
        self._wire += len(chunk)
        reason: str | None = None
        try:
            try:
                data = self._transfer.feed(chunk) if self._transfer else chunk
            except SitemapCut as cut:
                reason, data = cut.args
            try:
                data = self._file.feed(data)
            except SitemapCut as cut:
                reason, data = reason or cut.args[0], cut.args[1]
            self._parse(data)
        except SitemapCut as cut:
            reason = reason or cut.args[0]
        except (ElementTree.ParseError, ValueError, zlib.error) as exc:
            if reason is None:  # the tail of a cut document may not parse; the cut stands
                self._fail(exc)
        if reason:
            self.cut = self.cut or reason
        return not self.stopped

    def stop(self, reason: str) -> None:
        """The caller stopped reading (time, network or the wire cap)."""
        if not self.stopped:
            self.cut = reason

    def finish(self) -> SitemapRead:
        if not self.stopped:
            try:
                self._parse(self._file.flush())
                if self._reader is not None:
                    self._add(self._reader.close())
            except SitemapCut as cut:
                self.cut = cut.args[0]
            except (ElementTree.ParseError, ValueError, zlib.error) as exc:
                self._fail(exc)
        kind = self._reader.kind if isinstance(self._reader, _Locs) else "text"
        # A body that never parsed, or a text body with no URL (a plain-text error page).
        if self._reader is None or (not self._urls and (self._error or kind == "text")):
            kind = "none"
        return SitemapRead(
            kind=kind,
            urls=tuple(self._urls),
            cut=self.cut or (self._error if self._urls else None),
            wire_bytes=self._wire,
            bytes=self._bytes,
        )

    def _fail(self, exc: Exception) -> None:
        self._error = f"the document stopped being a valid sitemap ({type(exc).__name__})"
        logger.warning(
            {"operation": "diagnostic", "event": "sitemap_invalid", "reason": type(exc).__name__}
        )

    def _parse(self, data: bytes) -> None:
        if not data or self.cut:
            return
        if self._bytes + len(data) > self._max_bytes:
            data = data[: self._max_bytes - self._bytes]
            self._bytes = self._max_bytes
            self._parse_into(data)
            raise SitemapCut(f"the size cap of {_mb(self._max_bytes)}", b"")
        self._bytes += len(data)
        self._parse_into(data)

    def _parse_into(self, data: bytes) -> None:
        if self._reader is None:
            # Leading whitespace or a byte-order mark before `<?xml` would fail the parser.
            data = data.lstrip(b" \t\r\n").removeprefix(b"\xef\xbb\xbf").lstrip(b" \t\r\n")
            if not data:
                return
            self._reader = _Locs() if data.startswith(b"<") else _Lines()
        self._add(self._reader.feed(data))

    def _add(self, urls: list[str]) -> None:
        room = self._max_urls - len(self._urls)
        self._urls.extend(urls[:room])
        if len(urls) > room:
            raise SitemapCut(f"the cap of {self._max_urls:,} URLs in one sitemap", b"")
