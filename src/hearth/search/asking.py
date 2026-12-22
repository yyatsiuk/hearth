"""The query forms of one search: what they share, and how a form that cannot run is reported."""

import asyncio
from collections.abc import Callable, Sequence

from hearth.models import SearchOptions
from hearth.search.backend import SearxngBackend
from hearth.search.forms import (
    ENGINE_TIME_USED,
    QUEUE_LIMIT,
    EngineOutcome,
    EngineTime,
    not_started,
)
from hearth.search.fusion import EngineList
from hearth.search.parsing import SiteFilter


class Asking:
    """The forms of one search share its engine time and its call deadline.

    Engine time is counted from the moment a form has its slot and start, so a search that
    queued behind others begins with all of it (docs/DESIGN.md section 10). The deadline is
    the call's own: a form still queued at it never ran, and its engines are reported as not
    started instead of being dropped from the answer.
    """

    def __init__(
        self,
        backend: SearxngBackend,
        options: SearchOptions,
        disabled: tuple[str, ...],
        unfiltered: frozenset[str],
        site: SiteFilter,
        *,
        engine_s: float,
        deadline: float,
    ) -> None:
        self._backend = backend
        self._options = options
        self._disabled = disabled
        self._unfiltered = unfiltered
        self.site = site
        self._engine_time = EngineTime(engine_s)
        self._deadline = deadline

    async def first(
        self,
        query: str,
        engines: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
    ) -> tuple[EngineOutcome, ...]:
        """The form every search asks. It waits for its turn as long as the caller does."""
        return await self._backend.ask(
            query,
            self._options,
            engines,
            self._disabled,
            on_answer,
            unfiltered=self._unfiltered,
            engine_time=self._engine_time,
            site=self.site,
        )

    async def both(
        self,
        sent: str,
        other: str,
        engines: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
    ) -> tuple[tuple[EngineOutcome, ...], tuple[EngineOutcome, ...]]:
        """The first form, and the second form of the engines that may be asked again.

        Where the backend allows it the two go side by side: in turn, a `site` search waited for
        two rounds (2.58 s, the first done at 1.45 s, 2026-12-21). What an engine says to the
        second is dropped when its first answer forbids asking again, as if it was not asked.
        """
        if not self._backend.takes_both(engines):
            outcomes = await self.first(sent, engines, on_answer)
            again = tuple(o.engine for o in outcomes if o.may_ask_again)
            return outcomes, await self.further(other, again) if again else ()
        tasks = (
            asyncio.create_task(self.first(sent, engines, on_answer)),
            asyncio.create_task(self.further(other, engines)),
        )
        try:
            outcomes, second = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        # The second form can end after the first failed; the failure is what is remembered.
        self._backend.heard(tuple(o for o in outcomes if o.error))
        allowed = {o.engine for o in outcomes if o.may_ask_again}
        return outcomes, tuple(o for o in second if o.engine in allowed)

    async def further(
        self, query: str, engines: tuple[str, ...], *, host_word: bool = False
    ) -> tuple[EngineOutcome, ...]:
        """An extra form, run within the engine time the earlier forms left and the deadline."""
        if self._engine_time.left_s <= 0:
            return not_started(engines, ENGINE_TIME_USED)
        if asyncio.get_running_loop().time() >= self._deadline:
            return not_started(engines, QUEUE_LIMIT)
        return await self._backend.ask(
            query,
            self._options,
            engines,
            self._disabled,
            deadline=self._deadline,
            engine_time=self._engine_time,
            unfiltered=self._unfiltered,
            site_scoped=host_word,
            site=self.site,
        )


def _why(outcome: EngineOutcome) -> str:
    if outcome.error:
        return outcome.error
    if outcome.stopped_after_s is not None:
        return f"no answer after {outcome.stopped_after_s:.3g} s"
    return "no answer"


def host_word_note(site: SiteFilter, hosted: Sequence[EngineOutcome], *, found: bool) -> str:
    """What the search that names the host as a plain word did: found, found nothing, or not."""
    hosts = " or ".join(site.hosts)
    if found:
        targets = " or ".join(f"site:{host}" for host in site.hosts)
        return (
            f"{targets} returned no matching page from any engine; these pages come from a "
            "second search that names the host as a plain word and keeps only that host."
        )
    answered = [o for o in hosted if o.answered]
    unanswered = [o for o in hosted if not o.answered]
    if answered:
        note = (
            f"A second search naming {hosts} as a plain word was also tried; it listed no "
            "matching page of the host either."
        )
        if unanswered:
            note += (
                f" {len(unanswered)} of {len(hosted)} engines could not be asked "
                f"({_why(unanswered[0])}), so the result is incomplete."
            )
        return note
    # Nothing was listed because nothing was heard, which is not the same as nothing existing.
    if all(o.not_started for o in hosted):
        what = f"could not be run ({_why(hosted[0])})"
    else:
        started = next(o for o in hosted if not o.not_started)
        what = f"was tried and failed ({_why(started)})"
    return (
        f"A second search naming {hosts} as a plain word {what}; the host may have pages "
        "it would have listed."
    )
