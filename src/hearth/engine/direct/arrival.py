"""One download as it comes in: how fast, when it must stop, and what is whole by then."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hearth.engine.direct.unfinished import FILE_CAP, Cut, answered_span, end_bytes, validator
from hearth.reading.request_budget import RequestBudget
from hearth.reading.timing import Download, Gathered

if TYPE_CHECKING:
    from hearth.engine.direct.second_connection import SecondConnection

# Kept back from the deadline when a download stops: to send the request for the end, and to
# parse. The parser stops by itself, so a longer document only gives fewer pages.
_ASK_S = 1.5
_PARSE_S = 4.0
_RECENT_S = 2.0  # The speed of the last seconds counts when it beats the average.


@dataclass(slots=True)
class Arrival:
    """One download as it comes in, and when it must stop."""

    budget: RequestBudget
    before: int  # Bytes of the file an earlier call left.
    left: int  # Bytes this answer brings.
    total: int
    end: int  # Bytes of the file's end still to ask for after a stop.
    latest_s: float  # A download that will be complete may take until this long before the end.
    resumable: bool = True  # Else nothing shows that a later answer is of the same file.
    part: bool = False  # A 206, which goes on with what an earlier call left.
    started: float = field(default_factory=time.monotonic)
    _mark: tuple[float, int] = (0.0, 0)
    _recent: float = 0.0

    def __post_init__(self) -> None:
        self._mark = (self.started, 0)

    def _speed(self, got: int, now: float) -> float:
        since, had = self._mark
        if now - since >= _RECENT_S:
            self._recent, self._mark = (got - had) / (now - since), (now, got)
        return max(self._recent, got / max(now - self.started, 0.001), 1.0)

    def stop_at(self, got: int, second: SecondConnection | None = None) -> float | None:
        """A file that will be here in time is never cut for the sake of its first pages, and one
        that cannot be continued is not cut at all. What a second connection may still bring
        never moves the stop: it may slow down, or take its bytes from the first."""
        speed = self._speed(got, time.monotonic())
        to_read = second.look(got, speed) if second else self.left - got
        if not self.resumable:
            return None
        if self.in_time(to_read / speed):
            return self.budget.deadline - self.latest_s
        end_s = second.end_s(speed) if second else None
        return self.cut_at(self.ask_s(speed) if end_s is None else end_s)

    def in_time(self, seconds: float) -> bool:
        return time.monotonic() + seconds <= self.budget.deadline - self.latest_s

    def ask_s(self, speed: float) -> float:
        """How long a request for the file's end takes."""
        return _ASK_S + self.end / speed if self.end else 0.0

    def cut_at(self, end_s: float) -> float:
        """When to stop a file that will be late, with so many seconds until its end is here."""
        kept = min(_PARSE_S + end_s, self._half())
        return self.budget.deadline - max(self.latest_s, kept)

    def has_room(self, speed: float) -> bool:
        """Whether a stop leaves time to ask for the end. Else asking earlier costs pages."""
        return _PARSE_S + self.ask_s(speed) <= self._half()

    def _half(self) -> float:
        return (self.budget.deadline - self.started) / 2

    def download(self, body: Gathered) -> Download:
        return Download(body, self.total, self.started, before=self.before)


def arrival(
    status: int, headers: Mapping[str, str], budget: RequestBudget | None, latest_s: float
) -> Arrival | None:
    """How to watch this answer's body; None for one of which no part can be asked for."""
    if budget is None or headers.get("content-encoding", "identity").lower() != "identity":
        return None
    if status == 206 and (span := answered_span(headers)) is not None:
        start, stop, total = span
        # An answer that does not run to the file's end means that an earlier call has the end.
        end = end_bytes(total) if stop == total else 0
        return Arrival(budget, start, stop - start, total, end, latest_s, part=True)
    size = headers.get("content-length", "")
    if (
        status != 200
        or not size.isdecimal()
        or not 0 < int(size) <= FILE_CAP
        or headers.get("accept-ranges", "").strip().lower() == "none"
    ):
        return None
    left, known = int(size), validator(headers) is not None
    return Arrival(budget, 0, left, left, end_bytes(left), latest_s, resumable=known)


class _Whole(Exception):
    """The second connection has brought the rest."""


@asynccontextmanager
async def cut_in_time(
    watched: Arrival | None, body: Gathered, second: SecondConnection | None = None
) -> AsyncIterator[Callable[[], None]]:
    """Raise `Cut` with what is in `body` when the download must stop; stop it quietly, with the
    whole of it in `body`, once a second connection has the rest.

    The caller calls what it gets after each piece of a PDF; before the first call nothing is cut.
    """
    if watched is None:
        yield lambda: None
        return
    limit = asyncio.timeout(None)

    def came() -> None:
        if second and second.completes(body):
            raise _Whole
        limit.reschedule(watched.stop_at(len(body), second))

    def settled() -> None:
        if second and second.completes(body):  # Else the next piece looks.
            limit.reschedule(time.monotonic())

    try:
        async with limit:
            if second:
                second.settled = settled
            try:
                yield came
            finally:
                if second:
                    second.settled = None
    except (TimeoutError, _Whole) as exc:
        if second and second.completes(body):
            second.join(body)
            return
        if isinstance(exc, _Whole) or not limit.expired():
            raise
        # Whoever joins a part to what is held counts its bytes, so it never has a gap.
        kept = second if watched.resumable and not watched.part else None
        end = await kept.end() if kept else b""
        gap = len(body), watched.left - len(end)
        raise Cut(
            b"".join((bytes(body), bytes(gap[1] - gap[0]) if end else b"", end)), gap
        ) from None
    finally:
        if second:
            await second.close()
