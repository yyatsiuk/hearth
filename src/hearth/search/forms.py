"""Engine evidence shared between an original query and one additional query form."""

from collections.abc import Sequence
from dataclasses import dataclass

from hearth.models import EngineHealth
from hearth.search.fusion import EngineList
from hearth.search.health import EMPTY_LANGUAGE, FORM_PARTIAL_PREFIX, GENERAL_ENGINES, SLOW_PREFIX
from hearth.search.parsing import PLAIN_WORDS_ENGINE, PLAIN_WORDS_NOTE, SearchPayload, SiteFilter
from hearth.search.topic import OFF_TOPIC, off_topic_engines


@dataclass(frozen=True)
class EngineOutcome:
    """One engine's answer, or why its request failed."""

    engine: str
    payload: SearchPayload | None = None
    reason: str | None = None
    connection_failed: bool = False
    stopped_after_s: float | None = None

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


def form_health(
    primary: Sequence[EngineOutcome],
    additional: Sequence[EngineOutcome],
    off_topic: frozenset[str],
    *,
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
            ok, reason = False, OFF_TOPIC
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
