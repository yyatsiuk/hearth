"""Monotonic timing for the reader queue and requests made to the site."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class Span:
    def __init__(self) -> None:
        self._active = 0
        self._started_at: float | None = None
        self._elapsed = 0.0

    @property
    def started(self) -> bool:
        return self._started_at is not None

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

    def stop(self) -> None:
        self._active -= 1
        if not self._active:
            assert self._started_at is not None
            self._elapsed += time.monotonic() - self._started_at

    @contextmanager
    def measure(self) -> Iterator[None]:
        self.start()
        try:
            yield
        finally:
            self.stop()


class ReadTiming:
    def __init__(self, *, call_deadline: float | None = None) -> None:
        self.call_deadline = call_deadline
        self.started_at = time.monotonic()
        self.reader = Span()
        self.host = Span()
        self.site = Span()

    def describe(self, reason: str) -> str:
        return f"{reason} ({self.detail()})"

    def detail(self) -> str:
        text = f"reader wait {self.reader.seconds:.1f} s"
        if self.host.seconds >= 0.05:
            text += f", host wait {self.host.seconds:.1f} s"
        return f"{text}, site {self.site.seconds:.1f} s"


def timeout_step(timing: ReadTiming | None) -> str:
    if timing is not None:
        elapsed = time.monotonic() - timing.started_at
        # Concurrent attempts can overlap. Give queue advice only when the host wait took
        # almost the entire wall clock and little of it was spent talking to the site.
        if (
            elapsed > 0
            and timing.host.seconds >= 0.9 * elapsed
            and timing.site.seconds <= 0.1 * elapsed
        ):
            return "Use another source or wait for this host's queue to clear."
    return "Retry this URL separately if you still need it."


# Bound just the wait to enter a transport's existing network_slot(url) context manager.
host_wait_deadline: ContextVar[float | None] = ContextVar("hearth_host_wait_deadline", default=None)
timing_scope: ContextVar[ReadTiming | None] = ContextVar("hearth_read_timing", default=None)
