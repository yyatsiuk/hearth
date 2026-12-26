"""A PDF whose download outlasts the call: stop in time, fetch its end, go on in the next call.

docs/DESIGN.md section 5, "A file that did not arrive". PDFium opens a file with a gap when it has
the end, where the cross-reference table is. So the download stops while there is time for one more
short request, for the end; the pages that lie wholly before the gap are read; and what arrived
stays in memory, for the next call to ask only for the rest.

Both readers use `whole_or_part` with their own way to send a request, so each request passes the
same admission, pacing, route and peer checks as any other. Bytes of two answers are joined only
when a validator (ETag or Last-Modified) shows that they belong to one version of the file.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, replace
from datetime import timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urldefrag, urlsplit

from hearth.egress.context import cache_partition
from hearth.models import Document
from hearth.raw_resource import RawResource
from hearth.reading.request_budget import RequestBudget, current_budget
from hearth.reading.timing import Download
from hearth.request_context import client_session

log = logging.getLogger(__name__)

# The largest PDF either reader downloads: reports and books of 58 to 127 MB are published.
FILE_CAP = 128 * 1024 * 1024
# Held for the next call, all files together: one of the largest and a 64 MiB one beside it.
_HELD_BYTES = FILE_CAP * 3 // 2
# The end of the file holds the cross-reference table and often the page tree. 0.5 MB opened
# files of 15 and 21 MB, where 0.25 MB left one of them with a single page (2026-12-26).
_END_BYTES = 512 * 1024
_END_SHARE = 50  # A longer file has a longer table: 1/50 of it.
UNFINISHED = "pdf_unfinished"  # The warning such a reading carries.
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


@dataclass(frozen=True, slots=True)
class Piece:
    """The part of a file a request asks for."""

    start: int
    stop: int  # The first byte not asked for.
    validator: str
    # Only this part is of use, not a whole file sent in its place. `If-Range` would ask for that.
    only: bool = False

    def headers(self) -> dict[str, str]:
        asked = {"range": f"bytes={self.start}-{self.stop - 1}"}
        return asked if self.only else {**asked, "if-range": self.validator}


def sent_whole(asked: Mapping[str, str], status: int) -> bool:
    """Whether a server that knows no ranges sent the whole file where only a part is of use."""
    return status == 200 and "range" in asked and "if-range" not in asked


Ask = Callable[[Piece | None], Awaitable[RawResource | None]]


class Cut(Exception):
    """The download was stopped in time to read what had arrived."""

    def __init__(self, body: bytes, missing: tuple[int, int]) -> None:
        super().__init__("The file was still downloading")
        self.body = body  # With zeros for the gap when the end of the file is here too.
        self.missing = missing


def validator(headers: Mapping[str, str]) -> str | None:
    """What `If-Range` may send (RFC 9110 section 13.1.5): a strong ETag or a settled date."""
    if (tag := headers.get("etag", "").strip()).startswith('"'):
        return tag
    modified = headers.get("last-modified", "").strip()
    try:
        age = parsedate_to_datetime(headers.get("date", "")) - parsedate_to_datetime(modified)
        # A file changed twice within one second keeps its date (RFC 9110 section 8.8.2.2).
        return modified if not tag and age >= timedelta(seconds=60) else None
    except (TypeError, ValueError):
        return None


def answered_span(headers: Mapping[str, str]) -> tuple[int, int, int] | None:
    """A 206's first byte, the first byte after it, and the size of the whole file."""
    found = _CONTENT_RANGE.fullmatch(headers.get("content-range", "").strip().lower())
    return (int(found[1]), int(found[2]) + 1, int(found[3])) if found else None


def end_bytes(total: int) -> int:
    return max(_END_BYTES, total // _END_SHARE)


def _total(raw: RawResource) -> int:
    return int(raw.headers["content-length"])  # `arrival` cuts no file without it.


def same_version(
    held: Mapping[str, str], got: Mapping[str, str], *, compared: bool = False
) -> bool:
    if (tag := held.get("etag")) or got.get("etag"):
        return tag == got.get("etag")
    # A 206 to `If-Range` may leave the date out: the server has compared it (RFC 9110, 15.3.7).
    modified = held.get("last-modified")
    return got.get("last-modified", modified if compared else None) == modified


def _same_file(held: RawResource, got: RawResource, *, compared: bool) -> bool:
    """Whether a 206 is a part of the version held. A signed address may change its query."""
    old, new = urlsplit(held.final_url), urlsplit(got.final_url)
    if (old.scheme, old.netloc, old.path) != (new.scheme, new.netloc, new.path):
        return False
    return same_version(held.headers, got.headers, compared=compared)


def _fits(held: RawResource, piece: Piece, got: RawResource) -> bool:
    """Whether the answer holds bytes from where the piece starts, and none past its end."""
    span = answered_span(got.headers) if got.status == 206 else None
    return (
        span is not None
        and (span[0], span[2]) == (piece.start, _total(held))
        and span[1] <= piece.stop
        and len(got.body) <= span[1] - span[0]
        and got.headers.get("content-encoding", "identity").lower() == "identity"
        and _same_file(held, got, compared=not piece.only)
    )


def _piece(raw: RawResource, *, end: bool = False) -> Piece:
    assert raw.missing is not None
    start, stop = raw.missing
    if end:
        start = max(start, stop - end_bytes(stop))
    return Piece(start, stop, validator(raw.headers) or "", only=end)


def _joined(held: RawResource, piece: Piece, got: RawResource) -> RawResource | None:
    """The file with this piece in its place; None when the piece does not belong to it."""
    if not _fits(held, piece, got):
        return None
    assert held.missing is not None
    first, last = held.missing
    view = memoryview(held.body)
    came = piece.start + len(got.body)
    if piece.start > first:  # The end of the file, which is of use only as a whole.
        if came != last:
            return None
        body = b"".join((view[:first], bytes(piece.start - first), got.body))
        missing: tuple[int, int] | None = (first, piece.start)
    else:
        rest = view[last:]
        gap = bytes(last - came) if rest else b""
        body = b"".join((view[:first], got.body, gap, rest))
        missing = (came, last) if came < last else None
    control = got.headers.get("cache-control", held.headers.get("cache-control", ""))
    headers = {**held.headers, "cache-control": control}
    return replace(
        held,
        final_url=got.final_url,
        headers=headers,
        body=body,
        missing=missing,
        fetched_at=got.fetched_at,
        redirect_count=got.redirect_count,
    )


async def whole_or_part(files: UnfinishedFiles, url: str, ask: Ask) -> RawResource | None:
    """The file at `url`, whole or with a gap (`RawResource.missing`) that has its end.

    `ask` sends one request, for a piece or for all, and gives None for a page of HTML. A file
    whose end cannot be had ends as a read that ran out of time does.
    """
    held = files.held(url)
    piece = _piece(held) if held else None
    got = await ask(piece)
    if held and piece and got is not None and got.status in {206, 416}:
        if (joined := _joined(held, piece, got)) is None:
            log.info("A part of a file did not fit what is held; downloading it again")
            files.drop(url)
            got = await ask(None)
        else:
            got = joined
    if got is None or got.missing is None:
        if held and got is not None and got.status == 200:
            files.drop(url)  # Whole now, or another version of the file.
        return got
    budget = current_budget.get()
    came = _progress(budget)
    files.keep(url, got)  # Also without its end: the next call then asks for all the rest.
    if len(got.body) != _total(got):
        end = _piece(got, end=True)
        try:
            tail = await ask(end)
        except Exception as exc:
            # The file was late before this request; why the request failed changes nothing.
            log.info("The end of an unfinished file did not come (%s)", type(exc).__name__)
            tail = None
        joined = _joined(got, end, tail) if tail is not None else None
        if joined is None:
            _say(budget, came)
            raise TimeoutError("Read timed out")
        got = joined
    if got.missing is None:
        files.drop(url)
        return got
    kept = files.keep(url, got)
    _say(budget, replace(came, kept=kept) if came else None)
    return replace(got, resumes=kept)


def _progress(budget: RequestBudget | None) -> Download | None:
    """The download as it stood when it stopped, should the read still run out of time."""
    file = budget.timing.file if budget else None
    return replace(file, stopped=time.monotonic()) if file else None


def _say(budget: RequestBudget | None, file: Download | None) -> None:
    if budget is not None:
        budget.timing.file = file


def reading(raw: RawResource, document: Document) -> Document:
    """The pages of a file with a gap, marked as such; without a page, the timeout it is."""
    assert raw.missing is not None
    if document.block and document.block.kind == "pdf_page_range":
        return document  # The number of pages is known.
    if not document.ok:
        raise TimeoutError("Read timed out")
    total = _total(raw)
    here = total - (raw.missing[1] - raw.missing[0])
    meta = {
        **document.meta,
        "pdf_arrived": f"{here / 1e6:.1f} of {total / 1e6:.1f} MB",
        **({"pdf_resumes": "true"} if raw.resumes else {}),
    }
    diagnostics = document.diagnostics
    warnings = (*diagnostics.warnings, UNFINISHED)
    return document.model_copy(
        update={
            "meta": meta,
            "diagnostics": diagnostics.model_copy(update={"warnings": warnings}),
        }
    )


type _Key = tuple[int | None, str, str]


class UnfinishedFiles:
    """What arrived of the files that were not finished, in memory for the next call.

    A file marked `no-store` is held for the agent session that read it only, and not at all for a
    read that names none, as in cache/open_pages.py. Signed-in reads do not come here.
    """

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._files: dict[_Key, tuple[float, RawResource]] = {}  # Oldest first.
        self._release: asyncio.TimerHandle | None = None

    @staticmethod
    def _keys(url: str) -> tuple[_Key, _Key]:
        address, partition = urldefrag(url).url, cache_partition()
        return (None, partition, address), (client_session.get(), partition, address)

    def held(self, url: str) -> RawResource | None:
        self._expire()
        found = [self._files[key] for key in self._keys(url) if key in self._files]
        return max(found, key=lambda entry: entry[0])[1] if found else None

    def keep(self, url: str, raw: RawResource) -> bool:
        shared, own = self._keys(url)
        key = shared if raw.storable else own
        if not self._seconds or (key[0] is None and not raw.storable):
            return False
        self.drop(url)
        self._files[key] = (time.monotonic() + self._seconds, raw)
        while sum(len(file.body) for _, file in self._files.values()) > _HELD_BYTES:
            del self._files[next(iter(self._files))]
        self._expire()
        return True

    def drop(self, url: str) -> None:
        for key in self._keys(url):
            self._files.pop(key, None)

    def close(self) -> None:
        self._files.clear()
        self._expire()

    def _expire(self) -> None:
        """Let go of what is too old, now and, without another read, on time."""
        now = time.monotonic()
        self._files = {key: entry for key, entry in self._files.items() if entry[0] > now}
        if self._release is not None:
            self._release.cancel()
            self._release = None
        if self._files:
            first = min(until for until, _ in self._files.values())
            loop = asyncio.get_running_loop()
            # An empty context: the timer must not keep a request's values alive.
            self._release = loop.call_later(first - now, self._expire, context=Context())


# Set while a public page is read (engine/ladder/public.py); any other request reads files whole.
unfinished_files: ContextVar[UnfinishedFiles | None] = ContextVar(
    "hearth_unfinished_files", default=None
)


@contextmanager
def keeping(files: UnfinishedFiles | None) -> Iterator[None]:
    token = unfinished_files.set(files)
    try:
        yield
    finally:
        unfinished_files.reset(token)
