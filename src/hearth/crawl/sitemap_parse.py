"""Incremental, bounded sitemap reading: gzip layers, XML or text, cut at a cap, never whole.

A sitemap arrives as chunks of wire bytes. Each chunk passes through at most two gzip
layers (a `Content-Encoding: gzip` transfer and a `.xml.gz` file; either, both or neither),
each decompressing at most `max_bytes`, and then into a streaming XML parser or a line
reader. Only the `<loc>` values are kept, so memory is bounded by the URL cap, not the
document size. Reaching a cap stops the read and keeps what was read.
"""

import logging
import zlib
from dataclasses import dataclass
from typing import Literal
from xml.etree import ElementTree
from xml.parsers import expat

__all__ = ["Gunzip", "SitemapRead", "SitemapStream"]

logger = logging.getLogger(__name__)

SitemapKind = Literal["urlset", "index", "text", "none"]
GZIP_MAGIC = b"\x1f\x8b"
# The text format allows one URL per line, at most 2,048 characters (sitemaps.org).
MAX_LINE = 8192
# A byte-order mark that announces UTF-16: the XML reader decodes it, so it is read as XML.
_UNKNOWN_ENCODING = expat.errors.codes[expat.errors.XML_ERROR_UNKNOWN_ENCODING]
UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")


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


class SitemapRefused(ValueError):
    """The document declares a DTD or entities; no encoding changes that."""


def _as_parse_error(exc: Exception) -> Exception:
    """Our own refusals pass through; an expat failure becomes the ParseError callers expect."""
    if isinstance(exc, expat.ExpatError):
        return ElementTree.ParseError(str(exc))
    return exc


class _Locs:
    """Streams `<loc>` values out of a urlset or sitemapindex with expat, keeping only the URLs.

    A DTD or entity declaration is refused by expat's own handlers, after it has decoded the
    document, so no encoding (UTF-16 internal entities expanded 706 bytes to 1,000,020
    characters, x10 per nesting level) gets past a scan of ASCII bytes. Every other encoding
    expat can decode, or that Python can map byte for byte, still reads: windows-1252 and the
    ISO-8859 family directly; a multi-byte declaration such as shift_jis is read as Latin-1,
    which keeps the ASCII a URL is made of.
    """

    def __init__(self) -> None:
        self._stack: list[str] = []
        self._text: list[str] = []
        self._found: list[str] = []
        self._started = False
        self._parser = self._new_parser(None)
        self.kind: SitemapKind = "none"

    def _new_parser(self, encoding: str | None) -> expat.XMLParserType:
        parser = expat.ParserCreate(encoding, namespace_separator="}")
        parser.buffer_text = True
        parser.StartElementHandler = self._start
        parser.EndElementHandler = self._end
        parser.CharacterDataHandler = self._chars
        parser.StartDoctypeDeclHandler = self._refuse
        parser.EntityDeclHandler = self._refuse
        return parser

    @staticmethod
    def _refuse(*_: object) -> None:
        raise SitemapRefused("it declares a DTD or entities, which are refused")

    def _start(self, tag: str, attributes: dict[str, str]) -> None:
        name = tag.rsplit("}", 1)[-1]
        if not self._stack:
            if name not in ("urlset", "sitemapindex"):
                raise ValueError(f"Not a sitemap: <{name}>")
            self.kind = "index" if name == "sitemapindex" else "urlset"
        self._stack.append(name)
        self._text.clear()

    def _chars(self, data: str) -> None:
        if self._stack[-1:] == ["loc"]:
            self._text.append(data)

    def _end(self, tag: str) -> None:
        name = self._stack.pop()
        # Only a <loc> directly inside <url> or <sitemap>; image and video locs are skipped.
        if name == "loc" and self._stack[-1:] in (["url"], ["sitemap"]) and self._text:
            self._found.append("".join(self._text).strip())
        self._text.clear()

    def feed(self, data: bytes) -> list[str]:
        try:
            self._parse(data)
        except (expat.ExpatError, ValueError) as exc:
            # expat cannot map a multi-byte or unknown declared encoding (pyexpat raises
            # ValueError for the first, ExpatError for the second) before it emits anything.
            unknown = (
                isinstance(exc, expat.ExpatError) and exc.code == _UNKNOWN_ENCODING
            ) or "multi-byte" in str(exc)
            if self._started or not unknown:
                raise _as_parse_error(exc) from exc
            self._parser = self._new_parser("iso-8859-1")
            try:
                self._parse(data)
            except (expat.ExpatError, ValueError) as again:
                raise _as_parse_error(again) from again
        self._started = True
        return self._drain()

    def _parse(self, data: bytes) -> None:
        self._parser.Parse(data, False)

    def close(self) -> list[str]:
        try:
            self._parser.Parse(b"", True)
        except expat.ExpatError as exc:
            raise _as_parse_error(exc) from exc
        return self._drain()

    def _drain(self) -> list[str]:
        found, self._found = self._found, []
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
        self._refused = False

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
            # A refused file is reported, not left to look like an empty sitemap.
            cut=self.cut or (self._error if self._urls or self._refused else None),
            wire_bytes=self._wire,
            bytes=self._bytes,
        )

    def _fail(self, exc: Exception) -> None:
        self._refused = isinstance(exc, SitemapRefused)
        self._error = (
            f"the document was refused: {exc}"
            if self._refused
            else f"the document stopped being a valid sitemap ({type(exc).__name__})"
        )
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
            xml = data.startswith((b"<", b"\x00<", *UTF16_MARKS))
            self._reader = _Locs() if xml else _Lines()
        self._add(self._reader.feed(data))

    def _add(self, urls: list[str]) -> None:
        room = self._max_urls - len(self._urls)
        self._urls.extend(urls[:room])
        if len(urls) > room:
            raise SitemapCut(f"the cap of {self._max_urls:,} URLs in one sitemap", b"")
