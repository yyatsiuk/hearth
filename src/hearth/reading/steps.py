"""Which step of a read took the time (docs/DESIGN.md section 5, Failing fast, Steps).

A refused read's log line had one number, and a reply said how the time went only for a
timeout. Each read now keeps the seconds of the steps it ran: the plain attempt, the render
and its settling, each recovery, the read through the user's browser, the copy lookup and
the paid fallback, plus the time it waited for the host's turn (pacing, which falls inside
the others). The steps travel in the document's `meta` (`read_steps`, never cached), reach
the daemon's log line, and a failed reply of 10 s or more states them in one line.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from hearth.models import BrowserTimings, Document

META = "read_steps"
# The steps in the order the ladder runs them, with the words a reply uses.
NAMES = {
    "cache_read": "cache lookup",
    "adapter": "site API",
    "video": "video",
    "direct": "file read",
    "plain": "plain HTTP",
    "render": "render",
    "settling": "settling",
    "recovery": "recovery",
    "owner": "owner's browser",
    "copy": "copy",
    "fallback": "paid fallback",
    "cache_write": "cache write",
    "save": "saving the file",
    "pacing": "pacing",
}
# Settling runs inside the render; the render's own time is the rest.
_INSIDE = {"settling": "render"}


@dataclass
class _Step:
    name: str
    seconds: dict[str, float]
    parent: "_Step | None"
    started: float | None

    def finish(self, now: float) -> None:
        if self.started is not None:
            self.seconds[self.name] = self.seconds.get(self.name, 0.0) + now - self.started
            self.started = None


_steps: ContextVar[dict[str, float] | None] = ContextVar("hearth_read_steps", default=None)
_open: ContextVar[_Step | None] = ContextVar("hearth_read_step", default=None)


@contextmanager
def read_steps() -> Iterator[dict[str, float]]:
    """Collect the steps of one read; a read nested in another adds to the outer one."""
    current = _steps.get()
    if current is not None:
        yield current
        return
    collected: dict[str, float] = {}
    token = _steps.set(collected)
    try:
        yield collected
    finally:
        _steps.reset(token)


@contextmanager
def step(name: str) -> Iterator[None]:
    """Time one step. A step inside another counts only where it belongs (settling in the
    render); a render inside a copy route is the copy's time, not a second render."""
    steps = _steps.get()
    parent = _open.get()
    if name not in NAMES or steps is None or (parent.name if parent else None) != _INSIDE.get(name):
        yield
        return
    running = _Step(name, steps, parent, time.monotonic())
    token = _open.set(running)
    try:
        yield
    finally:
        _open.reset(token)
        running.finish(time.monotonic())


@contextmanager
def uncounted() -> Iterator[None]:
    """Work beside another step: the read's time is the other step's, and the wait for this."""
    token = _steps.set(None)
    try:
        yield
    finally:
        _steps.reset(token)


def stop_task_steps[T](work: asyncio.Future[T]) -> None:
    """Count a discarded task's open steps only until the caller stops waiting for it."""
    if isinstance(work, asyncio.Task):
        now = time.monotonic()
        running = work.get_context().get(_open)
        # A task inherits its caller's surrounding step. That step still belongs to the caller.
        while running is not None and running is not _open.get():
            running.finish(now)
            running = running.parent


async def timed[T](name: str, work: Awaitable[T]) -> T:
    """Await `work` as the step `name`."""
    with step(name):
        return await work


def note_pacing(seconds: float) -> None:
    """The read's wait for the host's turn, kept beside its steps."""
    if (steps := _steps.get()) is not None:
        steps["pacing"] = seconds


def encoded(steps: dict[str, float], pacing_s: float = 0.0) -> str:
    """The steps as stored in `meta`: seconds by step, the render without its settling."""
    seconds = dict(steps)
    if "render" in seconds:
        seconds["render"] = max(0.0, seconds["render"] - seconds.get("settling", 0.0))
    if pacing_s:
        seconds["pacing"] = pacing_s
    # Keep short file reads and commits visible. Inapplicable routes take less than 1 ms.
    ordered = {
        name: round(seconds[name], 3)
        for name in NAMES
        if name in seconds and seconds[name] >= 0.001
    }
    return json.dumps(ordered, separators=(",", ":"))


def finish_read(document: Document, total_ms: int, steps: dict[str, float]) -> Document:
    """Attach this request's elapsed time and stages after the work it waited for."""
    # Reused rows (including older ones) can hold timings from capturing the page.
    timings: dict[str, int | None] = (
        dict.fromkeys(BrowserTimings.model_fields) if document.cached else {}
    )
    timings["total_ms"] = total_ms
    return document.model_copy(
        update={
            "diagnostics": document.diagnostics.model_copy(update=timings),
            "meta": {**document.meta, META: encoded(steps)},
        }
    )


def decoded(meta: dict[str, str]) -> dict[str, float]:
    """The steps a document carries; empty for one read before steps were kept."""
    try:
        value = json.loads(meta.get(META, "{}"))
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        name: float(seconds)
        for name, seconds in value.items()
        if name in NAMES and isinstance(seconds, int | float)
    }


def time_line(meta: dict[str, str], total_ms: int) -> str:
    """Time the caller spent on the read, with the measured steps that ran."""
    total = f"Time: {total_ms / 1000:.1f} s total"
    steps = {name: seconds for name, seconds in decoded(meta).items() if seconds >= 0.05}
    if not steps:
        return total
    pacing = steps.pop("pacing", None)
    parts = [f"{NAMES[name]} {seconds:.1f} s" for name, seconds in steps.items()]
    if pacing is None:
        return total + ", " + ", ".join(parts)
    if not parts:
        return f"{total}, waiting for the host's turn {pacing:.1f} s"
    return (
        total + ", " + ", ".join(parts) + f" (of which waiting for the host's turn {pacing:.1f} s)"
    )
