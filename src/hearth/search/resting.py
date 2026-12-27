"""Leave an engine alone for a while once it keeps answering without results.

A search engine that refuses a client does not always say so. On 2026-12-26 DuckDuckGo answered
every query with HTTP 202 and an empty body: SearXNG reported a parsing error or an ordinary
empty list, never paused the engine, and hearth asked it hundreds of times an hour. Three such
answers in a row now give the engine a rest, longer each time one test query fails after it.
"""

import time
from collections.abc import Callable, Mapping, Sequence

from hearth.search.forms import EngineOutcome, usable_rows
from hearth.search.parsing import has_search_syntax

STRIKES = 3
FIRST_REST_S = 300.0
LONGEST_REST_S = 3600.0
_PROBE_S = 30.0
# "suspended" keeps the engine from being asked the second form of the same search (forms.py).
REASON = "suspended: hearth is resting it after repeated answers without results"
# Not a refusal: hearth's or SearXNG's own time limit, or a pause SearXNG already made.
_NOT_REFUSED = ("timeout", "timed out", "suspended")


class Resting:
    """Which engines rest now. One daemon keeps one; nothing is stored."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._strikes: dict[str, int] = {}
        self._rests: dict[str, int] = {}
        self._until: dict[str, float] = {}
        self._probing: set[str] = set()

    def split(self, engines: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The engines to ask and those that rest. A search is never left with none to ask."""
        now = self._clock()
        resting = tuple(e for e in engines if self._until.get(e, now) > now)
        if len(resting) == len(engines):
            return engines, ()
        return tuple(e for e in engines if e not in resting), resting

    def rest(self, engine: str, seconds: float, *, probe: bool = False) -> None:
        """An engine that said how long to wait. With `probe`, one search alone tries it after."""
        self._until[engine] = self._clock() + seconds
        if probe:
            self._probing.add(engine)

    def holds(self, engine: str) -> bool:
        """Is this engine to be left alone by the search asking now?"""
        now = self._clock()
        if self._until.get(engine, now) > now:
            return True
        if engine in self._probing:
            self._until[engine] = now + _PROBE_S  # this search tries it; the others wait
        return False

    def answered(self, engine: str) -> None:
        self._probing.discard(engine)
        self._strikes.pop(engine, None)
        self._rests.pop(engine, None)
        self._until.pop(engine, None)

    def heard(
        self, queries: Mapping[str, str], outcomes: Sequence[EngineOutcome], *, narrowed: bool
    ) -> None:
        """Count the answers of one form. `narrowed`: a site or date limit may empty a list."""
        useful = {o.engine for o in outcomes if usable_rows(o)}
        for outcome in outcomes:
            engine = outcome.engine
            if outcome.payload is not None and outcome.payload.results:
                self.answered(engine)
            elif _refused(outcome) or (
                # An empty list says something only when the other engines found pages for
                # the same plain words.
                outcome.answered
                and not narrowed
                and len(useful) >= 2
                and not has_search_syntax(queries.get(engine, ""))
            ):
                self._strike(engine)

    def _strike(self, engine: str) -> None:
        now = self._clock()
        if self._until.get(engine, now) > now:
            return  # Asked before the rest began.
        strikes = self._strikes.get(engine, 0) + 1
        self._strikes[engine] = strikes
        rests = self._rests.get(engine, 0)
        if strikes >= STRIKES or rests:
            self._until[engine] = now + min(LONGEST_REST_S, FIRST_REST_S * 2**rests)
            self._rests[engine] = min(rests + 1, 8)
            self._strikes.pop(engine, None)


def _refused(outcome: EngineOutcome) -> bool:
    reason = (outcome.error or "").lower()
    return bool(
        reason
        and not outcome.not_started
        and not outcome.connection_failed
        and not any(term in reason for term in _NOT_REFUSED)
    )


def rested(engine: str) -> EngineOutcome:
    return EngineOutcome(engine, reason=REASON)
