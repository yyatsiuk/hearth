"""Which of the requests waiting for one host goes first (docs/DESIGN.md section 10).

An `evidence` call reads several results, and some share a host. Every request of a page
waits at two per-host queues: the gate's admission (`policy.py`) and, for a render, the
turn to open a Chrome page for the host (`engine/browser/queue.py`). Without an order a
lower-ranked page that asked first held the host while a better-ranked one waited: on
2026-11-26 an agent's call left `[1] www.edmunds.com` with 5.9 s of reader wait behind a
render of `[3]` that was itself waiting for admission.

The decisions here are pure. Requests of one call go in the order of their keys
(`HostPlace.key`); between calls, and for requests outside an evidence call, the order is
what it was before: a plain request of an evidence call (`urgent`) starts before others,
otherwise first come, first served.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from hearth.request_context import HostPlace


@dataclass(eq=False, slots=True)
class Waiter:
    """One request waiting at a host's queue; compared by identity."""

    urgent: bool = False
    place: HostPlace | None = None
    optional: bool = False

    def key(self) -> tuple[int, ...]:
        assert self.place is not None
        return self.place.key(urgent=self.urgent)


def same_call(one: Waiter, other: Waiter) -> bool:
    return one.place is not None and other.place is not None and one.place.call is other.place.call


def _held_elsewhere(me: Waiter, waiting: Sequence[Waiter]) -> bool:
    """The rule between calls: a request that is not urgent waits while an urgent request of
    other work waits for the host."""
    return not me.urgent and any(
        other.urgent and not same_call(other, me) for other in waiting if other is not me
    )


def goes_later(me: Waiter, waiting: Sequence[Waiter]) -> bool:
    """Whether `me` lets another request waiting for the same host start before it.

    Within a call the better key goes first, unless that request is itself held by an
    urgent request of other work: deferring to a held request could close a cycle across
    two calls (each waiting for the other), so only a request free to start is deferred to.
    Equal keys do not defer to each other.
    """
    if _held_elsewhere(me, waiting):
        return True
    if me.place is None:
        return False
    mine = me.key()
    return any(
        same_call(other, me) and other.key() < mine and not _held_elsewhere(other, waiting)
        for other in waiting
        if other is not me
    )


def bypasses(me: Waiter, holder: Waiter | None) -> bool:
    """Whether `me` may set up its render although `holder` has the host's turn: the
    holder is a lower-ranked page of the same call (the gate then admits `me` first)."""
    return holder is not None and same_call(me, holder) and me.key() < holder.key()


def next_turn(waiting: Sequence[Waiter]) -> Waiter | None:
    """Who takes a free turn: the call of the longest waiter, its best-ranked page.

    First come, first served between calls; within the call of the first waiter, the best
    key. One choice for everyone, so no two waiters can each wait for the other.
    """
    if not waiting:
        return None
    first = waiting[0]
    if first.place is None:
        return first
    return min((w for w in waiting if w is first or same_call(w, first)), key=Waiter.key)
