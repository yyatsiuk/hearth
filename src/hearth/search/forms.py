"""Engine evidence shared between an original query and one additional query form."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from hearth.models import EngineHealth
from hearth.search.fusion import EngineList
from hearth.search.health import EMPTY_LANGUAGE, FORM_PARTIAL_PREFIX, GENERAL_ENGINES, SLOW_PREFIX
from hearth.search.parsing import PLAIN_WORDS_ENGINE, PLAIN_WORDS_NOTE, SearchPayload, SiteFilter
from hearth.search.topic import OFF_TOPIC, PHRASE_KEPT, lists_phrases, off_topic_engines


@dataclass
class EngineTime:
    """The engine time one search may use, counted from each form's admission to its end.

    Queueing behind other searches and waiting for a start are not engine time: a search that
    waited its turn still has all of its time when it begins.
    """

    limit_s: float
    used_s: float = 0.0

    @property
    def left_s(self) -> float:
        return max(self.limit_s - self.used_s, 0.0)


QUEUE_LIMIT = "not started: the time limit passed while it waited in the search queue"
ENGINE_TIME_USED = "not started: the earlier searches of this query had used its time"


@dataclass(frozen=True)
class EngineOutcome:
    """One engine's answer, or why its request failed or never began."""

    engine: str
    payload: SearchPayload | None = None
    reason: str | None = None
    connection_failed: bool = False
    stopped_after_s: float | None = None
    not_started: bool = False

    @property
    def error(self) -> str | None:
        if self.payload is not None:
            # An unrecognised engine name can receive failures for other engines.
            return dict(self.payload.unresponsive_engines).get(self.engine)
        return self.reason

    @property
    def answered(self) -> bool:
        return self.payload is not None and self.error is None

    @property
    def may_ask_again(self) -> bool:
        reason = (self.error or "").lower()
        return not self.connection_failed and not any(
            term in reason
            for term in ("captcha", "429", "rate-limit", "too many requests", "suspended")
        )


def not_started(engines: Sequence[str], reason: str) -> tuple[EngineOutcome, ...]:
    """A form that never began: its engines are named, and it is not an empty answer."""
    return tuple(EngineOutcome(engine, reason=reason, not_started=True) for engine in engines)


def usable_rows(outcome: EngineOutcome, site: SiteFilter | None = None) -> bool:
    """Does this answer hold a row that can reach the listing?

    Fusion drops a row credited only to other engines (SearXNG answers an engine name it does
    not know with its default engines), and a site search keeps only the host's pages. An engine
    that returned only such rows has not answered, whatever the length of its list.
    """
    if outcome.payload is None:
        return False
    return any(
        (not row.engines or outcome.engine in row.engines)
        and (site is None or not site.active or site.allows(row.url))
        for row in outcome.payload.results
    )


def engine_lists(
    outcomes: Sequence[EngineOutcome], *, include_failed: bool = False
) -> list[EngineList]:
    # Missing replies matter for coverage. Only actual replies establish engine order in fusion.
    return [
        EngineList(o.engine, o.payload.results if o.payload else ())
        for o in outcomes
        if include_failed or o.payload is not None
    ]


def has_site_results(lists: Sequence[EngineList], site: SiteFilter) -> bool:
    return any(
        site.allows(row.url)
        for group in lists
        for row in group.results
        if not row.engines or group.engine in row.engines
    )


def topicality(
    query: str, primary: Sequence[EngineList], additional: Sequence[EngineList]
) -> frozenset[str]:
    if not additional:
        return off_topic_engines(query, primary)
    all_rows = {e.engine: e.results for e in primary}
    for extra in additional:
        all_rows[extra.engine] = all_rows.get(extra.engine, ()) + extra.results
    return off_topic_engines(query, [EngineList(name, rows) for name, rows in all_rows.items()])


def _holds_phrases(phrases: Sequence[re.Pattern[str]], outcomes: Sequence[EngineOutcome]) -> bool:
    """Did any of these answers list a page that holds every quoted phrase?"""
    return any(
        lists_phrases(phrases, EngineList(o.engine, o.payload.results))
        for o in outcomes
        if o.payload is not None
    )


def form_health(
    primary: Sequence[EngineOutcome],
    additional: Sequence[EngineOutcome],
    off_topic: frozenset[str],
    *,
    phrases: Sequence[re.Pattern[str]] = (),
    uses_syntax: bool,
    suggest_language: bool,
) -> tuple[tuple[EngineHealth, ...], frozenset[str]]:
    more: dict[str, list[EngineOutcome]] = {}
    for outcome in additional:
        more.setdefault(outcome.engine, []).append(outcome)
    failed = set()
    health = []
    for first in primary:
        group = (first, *more.get(first.engine, ()))
        successes = [o for o in group if o.answered]
        if not successes:
            failed.add(first.engine)
        answered = successes[0] if successes else first
        reason = answered.error
        ok = bool(successes)
        if ok and first.engine in off_topic:
            # The listing keeps its pages that hold the quote (search/topic.py), so the
            # engine did contribute: it is not reported as only answering about something else.
            kept = _holds_phrases(phrases, successes)
            ok, reason = kept, PHRASE_KEPT if kept else OFF_TOPIC
        elif ok:
            note = PLAIN_WORDS_NOTE if first.engine == PLAIN_WORDS_ENGINE and uses_syntax else None
            reason = note
            if all(o.payload and not o.payload.results for o in successes):
                empty = "no results"
                if suggest_language and first.engine in GENERAL_ENGINES:
                    ok, empty = False, EMPTY_LANGUAGE
                reason = f"{empty} ({note})" if note else empty
            if len(successes) < len(group):
                other = next(o for o in group if o not in successes)
                detail = other.error or "stopped waiting"
                partial = FORM_PARTIAL_PREFIX + detail
                reason = partial if ok else f"{reason}; {partial}"
        elif answered.stopped_after_s is not None:
            ok, reason = True, f"{SLOW_PREFIX}{answered.stopped_after_s:.3g} s"
        health.append(EngineHealth(name=first.engine, ok=ok, reason=reason))
    return tuple(health), frozenset(failed)
