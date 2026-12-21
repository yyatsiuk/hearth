"""Judge the coverage of the listings that survive filtering, deduplication and the limit."""

import unicodedata

from hearth.models import EngineHealth, SearchResponse, SearchStatus
from hearth.search.parsing import phrase_patterns
from hearth.search.result_copies import page_key
from hearth.search.snippet_parts import topic_snippet
from hearth.search.topic import OFF_TOPIC, content_terms, holds_phrases, matches_topic

# In evals/search/scripts-r1.csv both engines supplied CJK pages. Yandex carried the
# other scripts below. No script-specific verdict for scripts without such evidence.
_CJK = {"CJK", "IDEOGRAPHIC", "HIRAGANA", "KATAKANA", "HANGUL"}
_YANDEX = {"CYRILLIC", "ARABIC", "HEBREW", "GREEK", "DEVANAGARI"}


# These reasons travel in the existing engine-health wire format, including cached replies.
EMPTY_LANGUAGE = "no results; try lang"
# The four packaged web engines supplied ordinary listings in the multilingual search eval.
GENERAL_ENGINES = frozenset({"duckduckgo web", "yandex", "yahoo", "naver"})
SLOW_PREFIX = "slow; stopped waiting after "
PARTIAL_PREFIX = "incomplete comparison searches: "
FORM_PARTIAL_PREFIX = "one search form incomplete: "
UNFILTERED_PREFIX = "asked without the date filter: "


def note_unfiltered(
    health: tuple[EngineHealth, ...], names: frozenset[str]
) -> tuple[EngineHealth, ...]:
    """Say, in the health line, which engines were asked without the search's time window.

    An engine that cannot filter by date (SearXNG skips it under a window and answers nothing)
    is asked without the window; the page-date check then decides what stays. An engine that
    already carries a worse reason keeps that reason.
    """
    return tuple(
        e.model_copy(update={"reason": UNFILTERED_PREFIX + "it cannot filter by date"})
        if e.name in names and e.ok and e.reason is None
        else e
        for e in health
    )


def engine_choice_note(response: SearchResponse) -> str:
    if response.disabled_engines:
        return "off by choice: " + ", ".join(response.disabled_engines)
    return ""


def _script_engines(query: str) -> set[str]:
    scripts = {
        unicodedata.name(c, "").partition(" ")[0]
        for c in unicodedata.normalize("NFKC", query)
        if not c.isascii() and c.isalpha()
    }
    if scripts & _CJK:
        return {"yandex", "naver"}
    return {"yandex"} if scripts & _YANDEX else set()


def retry_fact(engine: EngineHealth) -> str:
    """Name a request a retry could complete, including a locally cancelled wait."""
    name = " ".join(engine.name.split())[:80]
    reason = engine.reason or ""
    if engine.ok and reason.startswith(SLOW_PREFIX):
        return f"Hearth stopped waiting for {name} after {reason.removeprefix(SLOW_PREFIX)}"
    if engine.ok and reason.startswith((PARTIAL_PREFIX, FORM_PARTIAL_PREFIX)):
        return f"some requests to {name} failed or were cut off"
    if engine.ok or reason == OFF_TOPIC:
        return ""
    if reason.startswith(EMPTY_LANGUAGE):
        fact = "returned no results"
    elif "suspend" in reason.lower():
        fact = "was suspended"
    elif "timeout" in reason.lower() or "timed out" in reason.lower():
        fact = "timed out"
    else:
        fact = "failed"
    return f"{name} {fact}"


def _contributors(response: SearchResponse) -> set[str]:
    healthy = {e.name for e in response.engines if e.ok}
    terms = content_terms(response.query)
    phrases = phrase_patterns(response.query)
    contributors: set[str] = set()
    for result in response.results:
        sources = healthy.intersection(result.engines)
        if sources - contributors and (
            not terms
            or holds_phrases(phrases, result.title, result.snippet, result.url)
            or matches_topic(terms, result.title, topic_snippet(result.snippet), result.url)
        ):
            contributors.update(sources)
            if len(contributors) >= 2:
                break
    return contributors


def coverage_issues(response: SearchResponse) -> tuple[str, ...]:
    limit = response.requested_results
    if limit is None and not response.engines:
        return ()  # Named evidence URLs bypass search entirely.
    # Fusion already merged publisher aliases; count referral links and docs twins once.
    pages = len({page_key(r.url) for r in response.results})
    missed = {e.name: fact for e in response.engines if (fact := retry_fact(e))}
    issues = []
    if limit is not None and pages < limit and (not pages or missed):
        issues.append(f"{pages} of {limit} requested pages returned")
    if not pages:
        issues.append("no engine contributed on-topic pages")
    elif missed:
        contributors = _contributors(response)
        others = [fact for name, fact in missed.items() if name not in contributors]
        if len(contributors) == 1 and others:
            issues.append("only one engine contributed on-topic pages")
        if issues:
            issues.append(others[0] if others else next(iter(missed.values())))
    specialists = _script_engines(response.query).intersection(e.name for e in response.engines)
    failures = {
        e.name
        for e in response.engines
        if not e.ok and e.reason != OFF_TOPIC and not (e.reason or "").startswith(EMPTY_LANGUAGE)
    }
    if specialists and specialists <= failures:
        names = ", ".join(sorted(specialists))
        issues.append(
            f"all requested engines with measured coverage for this script failed ({names})"
        )
    return tuple(issues)


def degraded(response: SearchResponse) -> bool:
    return bool(coverage_issues(response))


def status(response: SearchResponse) -> SearchStatus:
    if response.failed:
        return "error"
    return ("degraded" if degraded(response) else "ok") if response.results else "empty"
