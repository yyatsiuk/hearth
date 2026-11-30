"""Which step of a read took the time (docs/DESIGN.md section 5, Failing fast, Steps).

A refused read's log line had one number, and a reply said how the time went only for a
timeout. Each read now keeps the seconds of the steps it ran: the plain attempt, the render
and its settling, each recovery, the read through the owner's browser, the copy lookup and
the paid fallback, plus the time it waited for the host's turn (pacing, which falls inside
the others). The steps travel in the document's `meta` (`read_steps`, never cached), reach
the daemon's log line, and a failed reply of 10 s or more states them in one line.
"""

import json
import time
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

META = "read_steps"
# The steps in the order the ladder runs them, with the words a reply uses.
NAMES = {
    "plain": "plain HTTP",
    "render": "render",
    "settling": "settling",
    "recovery": "recovery",
    "owner": "owner's browser",
    "copy": "copy",
    "fallback": "paid fallback",
    "pacing": "pacing",
}
# Settling runs inside the render; the render's own time is the rest.
_INSIDE = {"settling": "render"}

_steps: ContextVar[dict[str, float] | None] = ContextVar("hearth_read_steps", default=None)
_open: ContextVar[str | None] = ContextVar("hearth_read_step", default=None)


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
    if name not in NAMES or steps is None or _open.get() != _INSIDE.get(name):
        yield
        return
    token = _open.set(name)
    started = time.monotonic()
    try:
        yield
    finally:
        _open.reset(token)
        steps[name] = steps.get(name, 0.0) + time.monotonic() - started


async def timed[T](name: str, work: Awaitable[T]) -> T:
    """Await `work` as the step `name`."""
    with step(name):
        return await work


def note_pacing(seconds: float) -> None:
    """The read's wait for the host's turn, kept beside its steps."""
    if (steps := _steps.get()) is not None:
        steps["pacing"] = seconds


def encoded(steps: dict[str, float], pacing_s: float) -> str:
    """The steps as stored in `meta`: seconds by step, the render without its settling."""
    seconds = dict(steps)
    if "render" in seconds:
        seconds["render"] = max(0.0, seconds["render"] - seconds.get("settling", 0.0))
    if pacing_s >= 0.05:
        seconds["pacing"] = pacing_s
    # A step that ran but did nothing (a recovery that does not apply) is not listed.
    ordered = {
        name: round(seconds[name], 1) for name in NAMES if name in seconds and seconds[name] >= 0.05
    }
    return json.dumps(ordered, separators=(",", ":"))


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


def time_line(meta: dict[str, str]) -> str | None:
    """'Time: render 3.1 s, recovery 8.0 s, ...' for a reply, or None when nothing was kept."""
    steps = {name: seconds for name, seconds in decoded(meta).items() if seconds >= 0.1}
    if not steps:
        return None
    pacing = steps.pop("pacing", None)
    parts = [f"{NAMES[name]} {seconds:.1f} s" for name, seconds in steps.items()]
    if pacing is None:
        return "Time: " + ", ".join(parts)
    if not parts:
        return f"Time: waiting for the host's turn {pacing:.1f} s"
    return "Time: " + ", ".join(parts) + f" (of which waiting for the host's turn {pacing:.1f} s)"
