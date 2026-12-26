"""Monotonic timing for the reader queue and requests made to the site."""

import time
from asyncio import CancelledError, Timeout, get_running_loop
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.models import READ_WALL_S, BlockInfo
from hearth.tools.caller import arg, command, scrape_step, sizing, unlock_step, words

if TYPE_CHECKING:
    from hearth.models import Document

HOST_QUEUE = "host_queue"
READER_QUEUE = "reader_queue"
NOT_STARTED = "not_started"
# Seconds a read needs besides the download: reaching the site and parsing the file.
_AFTER_DOWNLOAD_S = 10


class Gathered:
    """A body as it arrives, kept in its pieces and joined once: `bytes(gathered)`.

    macOS keeps what a growing buffer of this size frees as dirty memory: each PDF of 127 MB
    read through a `bytearray` left the process 125 MB larger (2026-12-26).
    """

    __slots__ = ("_pieces", "_size")

    def __init__(self) -> None:
        self._pieces: list[bytes] = []
        self._size = 0

    def extend(self, piece: bytes) -> None:
        self._pieces.append(piece)
        self._size += len(piece)

    def part(self, start: int, stop: int) -> bytes:
        out, at = bytearray(), 0
        for piece in self._pieces:
            if at >= stop:
                break
            out += piece[max(0, start - at) : stop - at]
            at += len(piece)
        return bytes(out)

    def join(self, at: int, rest: "Gathered") -> None:
        """Keep the first `at` bytes and go on with `rest`."""
        while self._size > at:
            piece = self._pieces.pop()
            self._size -= len(piece)
            if self._size < at:
                self.extend(piece[: at - self._size])
        for piece in rest._pieces:
            self.extend(piece)

    def __len__(self) -> int:
        return self._size

    def __bytes__(self) -> bytes:
        return b"".join(self._pieces)


@dataclass(frozen=True, slots=True)
class Download:
    """A file still arriving: the reader's growing buffer, its declared size and its start.

    `before` counts the bytes an earlier call left. A download that was stopped in time has the
    moment it `stopped`, and is `kept` when the next call goes on with it.
    """

    body: Gathered
    total: int | None
    started: float
    before: int = 0
    stopped: float | None = None
    kept: bool = False

    def arrived(self) -> str:
        of = f" of {self.total / 1e6:.1f}" if self.total else ""
        return f"{(self.before + len(self.body)) / 1e6:.1f}{of} MB had arrived"

    def seconds_needed(self) -> int | None:
        """The whole download at the speed seen so far."""
        if not self.total or not self.body:
            return None
        took = (self.stopped or time.monotonic()) - self.started
        return round(self.total * took / len(self.body))


class Span:
    def __init__(self, parent: "Span | None" = None) -> None:
        # A parent span runs whenever this one does: the union of several waits.
        self._parent = parent
        self._active = 0
        self._started_at: float | None = None
        self._elapsed = 0.0
        self._interrupted = False

    @property
    def started(self) -> bool:
        return self._started_at is not None

    @property
    def pending_at_deadline(self) -> bool:
        return bool(self._active) or self._interrupted

    @property
    def seconds(self) -> float:
        if self._active:
            assert self._started_at is not None
            return self._elapsed + time.monotonic() - self._started_at
        return self._elapsed

    def start(self) -> None:
        if not self._active:
            self._started_at = time.monotonic()
        self._active += 1
        if self._parent is not None:
            self._parent.start()

    def stop(self) -> None:
        self._active -= 1
        if not self._active:
            assert self._started_at is not None
            self._elapsed += time.monotonic() - self._started_at
        if self._parent is not None:
            self._parent.stop()

    @contextmanager
    def measure(self) -> Iterator[None]:
        self.start()
        try:
            yield
        except (CancelledError, TimeoutError):
            self._interrupted = True
            raise
        finally:
            self.stop()


class ReadTiming:
    def __init__(self, *, call_deadline: float | None = None) -> None:
        self.call_deadline = call_deadline
        self.page_timeout: Timeout | None = None
        self.remembered_page_limit = False
        self.retained_document: Document | None = None
        self.retain_refusal: Callable[[Document], None] | None = None
        self.started_at = time.monotonic()
        # Time in hearth's own queues: a reader, host admission, a host's or an API's pacing.
        self.queue = Span()
        self.reader = Span(self.queue)
        self.host = Span(self.queue)
        self.site = Span()
        self.admitted = False
        self.no_time_to_navigate = False
        self.plain_rescue: ReadTiming | None = None
        self.queue_host: str | None = None
        # What the page showed when the read ran out of time (engine/ladder/still_loading.py).
        self.seen: str | None = None
        self.file: Download | None = None
        self._host_admission: tuple[float, float] | None = None
        self._wait_starts: list[float] = []

    @property
    def reached_page_limit(self) -> bool:
        return (
            self.remembered_page_limit
            or self.seen is not None
            or (self.page_timeout is not None and self.page_timeout.expired())
        )

    @contextmanager
    def host_admission(self, url: str) -> Iterator[float | None]:
        """Measure admission and record when a wait for the evidence host began."""
        waiting_since = (
            get_running_loop().time()
            if self.queue_host is not None and _hostname(url) == self.queue_host
            else None
        )
        if waiting_since is not None:
            self._wait_starts.append(waiting_since)
        try:
            with self.host.measure():
                yield waiting_since
        finally:
            if waiting_since is not None:
                self._wait_starts.remove(waiting_since)

    def record_admission(self, waiting_since: float | None) -> None:
        self.admitted = True
        if waiting_since is not None and self._host_admission is None:
            self._host_admission = (waiting_since, get_running_loop().time())

    @property
    def reached_queue_host(self) -> bool:
        return self._host_admission is not None

    def queued_behind(self, first_read_at: float, cutoff: float) -> bool:
        """At the cutoff, was this result at its own host's gate or admitted late?"""
        if self._host_admission is not None:
            waiting_since, admitted_at = self._host_admission
            return waiting_since <= cutoff and admitted_at > first_read_at
        return any(start <= cutoff for start in self._wait_starts)

    def unrequested(self) -> str | None:
        """Which queue to report when the read ran out of time before site contact."""
        # Some transports (for example a subprocess) have no measured site span.
        if self.admitted or self.site.started or (self.plain_rescue and self.plain_rescue.admitted):
            return None
        if self.host.pending_at_deadline:
            return HOST_QUEUE
        return READER_QUEUE if self.reader.pending_at_deadline or self.no_time_to_navigate else None

    def queue_timeout(self) -> BlockInfo | None:
        if (waiting := self.unrequested()) is None:
            return None
        turn = "a turn on this host" if waiting == HOST_QUEUE else "a free reader"
        seconds = self.host.seconds if waiting == HOST_QUEUE else self.reader.seconds
        return BlockInfo(
            kind="timeout",
            evidence=f"Waited {seconds:.1f} s for {turn}. The page was never requested.",
            suggestion="Retry this page, or send several pages in a batch.",
        )

    def describe(self, reason: str) -> str:
        return f"{reason} ({self.detail()})"

    def mostly_host_wait(self) -> bool:
        elapsed = time.monotonic() - self.started_at
        # Concurrent requests can overlap the host wait. Do not blame the queue if
        # more time was spent talking to the site than waiting for a turn.
        return self.host.seconds > elapsed / 2 and self.host.seconds > self.site.seconds

    def describe_timeout(self, reason: str) -> str:
        if self.mostly_host_wait():
            reason = (
                "Read timed out: most of the time was spent waiting for hearth's turn on this host"
            )
        elif self.file:
            reason = f"Read timed out: the file was still downloading, {self.file.arrived()}"
        return self.describe(reason)

    def detail(self) -> str:
        text = f"reader wait {self.reader.seconds:.1f} s"
        if self.host.seconds >= 0.05:
            text += f", host wait {self.host.seconds:.1f} s"
        return f"{text}, site {self.site.seconds:.1f} s"


def _hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""


_MORE_TIME = "allow more time with timeout_s (CLI --timeout), up to 120 s"
_MEMORY = " An immediate retry answers from memory for two minutes; fresh=true asks again."


def timeout_hint(*, outline: bool = False) -> str:
    if sizing():
        return _MORE_TIME
    if not outline and command() not in {"scrape", "outline"}:
        return "read with " + scrape_step("timeout_s=120", "--timeout 120")
    return f"allow more time with {arg('timeout_s')}, up to 120 s"


def render_step(suggestion: str, *, outline: bool) -> str:
    # These are hearth's generated BlockInfo suggestions, also found in older cache entries.
    suggestion = unlock_step(suggestion)
    lead, unlock, rest = suggestion.partition("`hearth unlock ")
    if unlock:
        cli = lead.replace("ask the user to run ", "run ").replace("Ask the user to run ", "Run ")
        suggestion = words(lead, cli) + unlock + rest
    if suggestion.startswith("For matching rows, "):
        if command() == "batch_scrape" and "save_to" in suggestion:
            return (
                f"For matching rows, pass {arg('query')} with row values and an exact column name."
            )
        if command() == "scrape" and "out_dir" in suggestion:
            return f"For matching rows, pass {arg('query')}."
        if command() in {"scrape", "batch_scrape"}:
            # A read no longer writes for an MCP caller, so its advice leaves no save out.
            for flags in ("omit out_dir and pass query", "omit out_dir"):
                suggestion = suggestion.replace(flags, words("call scrape(url, query)", flags))
            flags = "omit save_to and section"
            suggestion = suggestion.replace(flags, words("call scrape with no section", flags))
            for name in ("out_dir", "save_to", "section", "query"):
                suggestion = suggestion.replace(name, arg(name))
            return suggestion
        return (
            "For matching rows, use "
            + scrape_step('query="ROW COLUMN"', '--query "ROW COLUMN"')
            + "."
        )
    fresh = words("fresh=true", "--fresh")
    if not outline and command() not in {"outline", "scrape"}:
        fresh = scrape_step("fresh=true", "--fresh")
        suggestion = suggestion.replace(_MEMORY, f" Cached for two minutes. Retry with {fresh}.")
    return suggestion.replace(_MORE_TIME, timeout_hint(outline=outline)).replace(
        "fresh=true asks", fresh + " asks"
    )


def timeout_step(timing: ReadTiming | None, *, remembered: bool = False) -> str:
    """What a timeout saw and what is worth trying (docs/DESIGN.md section 5, Wording)."""
    memory = _MEMORY if remembered else ""
    if timing is not None:
        if timing.mostly_host_wait():
            return "Wait for this host's queue to clear or send fewer requests at once." + memory
        if timing.file:
            return _download_step(timing.file) + ("" if timing.file.kept else memory)
        if timing.seen == "no_response":
            return "The site sent no response in time; use another source." + memory
        if timing.seen == "no_text":
            return (
                "The page was still loading and showed no text; use another source, or "
                f"{_MORE_TIME}." + memory
            )
    return f"The page did not finish in time; use another source, or {_MORE_TIME}." + memory


def _download_step(file: Download) -> str:
    if file.kept:
        return "hearth keeps what has arrived for a few minutes: call again to go on with the rest."
    seconds = file.seconds_needed()
    if seconds is None:
        return f"The file did not arrive in time; use another source, or {_MORE_TIME}."
    needs = f"At this speed the whole file needs about {seconds} s to arrive"
    if seconds + _AFTER_DOWNLOAD_S > READ_WALL_S:
        return f"{needs}, more than the {READ_WALL_S} s limit; use another source."
    return f"{needs}; {_MORE_TIME}."


# Bound just the wait to enter a transport's existing network_slot(url) context manager.
host_wait_deadline: ContextVar[float | None] = ContextVar("hearth_host_wait_deadline", default=None)
timing_scope: ContextVar[ReadTiming | None] = ContextVar("hearth_read_timing", default=None)
