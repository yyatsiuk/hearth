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


timing_scope: ContextVar[ReadTiming | None] = ContextVar("hearth_read_timing", default=None)
