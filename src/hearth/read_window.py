"""When an `evidence` call's reads may run past their deadline (docs/DESIGN.md section 10).

Two rules, each decided from where the call's results stand at the deadline.

Searched results (`waited_for`): with fewer readings in hand than `pages` asks for, a call
whose caller left `wait_s` at its default waits a while longer for those of its three
best-ranked results still being read or waiting for a host or a reader, and for nothing
else. On 2026-11-26 a call about one car's cost to own answered without its first and
fourth results, both read in a 14 s window. An explicit `wait_s` is never extended.

Named pages (`named_until`): the caller asks for every page it names, so time a named page
spends in hearth's own queues (host admission, a host's spacing between starts, an API's
own pacing, a reader) does not count against its window. Three arXiv papers named in one
call could not all be asked in 6 s: the arXiv API is asked at most every 3 s.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

# The best-ranked results whose reads may hold a call past its deadline.
TOP = 3
# The longest interval hearth's own adaptive pacing puts between two starts at one host
# (throttle.py, `_INTERVAL_CEILING_S`). A named page may wait in hearth's queues at most
# this long for each of the call's named pages on its host: the wait for the interval left
# by earlier work, then one interval behind each page before it.
NAMED_PACING_S = 8.0


@dataclass(frozen=True, slots=True)
class Standing:
    """One distinct result at the deadline, in rank order."""

    running: bool  # still being read, or waiting for a host or a reader
    read: bool  # a usable reading in hand, a plain reading standing in included


def waited_for(results: Sequence[Standing], *, pages: int, top: int = TOP) -> frozenset[int]:
    """The places among `results` worth waiting for past the deadline; empty: none.

    Only when fewer readings are in hand than `pages`, and only results among the first
    `top` that are still running: a lower-ranked straggler extends nothing.
    """
    if sum(result.read for result in results) >= pages:
        return frozenset()
    return frozenset(place for place, result in enumerate(results[:top]) if result.running)


def named_until(deadline: float, queued_s: float, *, same_host: int) -> float:
    """When a named page's read ends: the call's deadline plus the time it has waited in
    hearth's own queues, at most `NAMED_PACING_S` for each named page on its host."""
    return deadline + min(max(queued_s, 0.0), max(same_host, 1) * NAMED_PACING_S)
