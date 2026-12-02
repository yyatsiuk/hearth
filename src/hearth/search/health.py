"""Judge the coverage of the listings that survive filtering, deduplication and the limit."""

import unicodedata

from hearth.models import SearchResponse
from hearth.result_copies import page_key
from hearth.search.topic import OFF_TOPIC, content_terms, matches_topic

# In evals/search/scripts-r1.csv both engines supplied CJK pages. Yandex carried the
# other scripts below. No script-specific verdict for scripts without such evidence.
_CJK = {"CJK", "IDEOGRAPHIC", "HIRAGANA", "KATAKANA", "HANGUL"}
_YANDEX = {"CYRILLIC", "ARABIC", "HEBREW", "GREEK", "DEVANAGARI"}


def _script_engines(query: str) -> set[str]:
    scripts = {
        unicodedata.name(c, "").partition(" ")[0]
        for c in unicodedata.normalize("NFKC", query)
        if not c.isascii() and c.isalpha()
    }
    if scripts & _CJK:
        return {"yandex", "naver"}
    return {"yandex"} if scripts & _YANDEX else set()


def coverage_issues(response: SearchResponse) -> tuple[str, ...]:
    limit = response.requested_results
    if limit is None and not response.engines:
        return ()  # Named evidence URLs bypass search entirely.
    # Fusion already merged publisher aliases; also count referral links and docs twins once.
    pages = len({page_key(r.url) for r in response.results})
    issues = []
    if limit is not None and pages < limit:
        issues.append(f"{pages} of {limit} requested pages returned")
    healthy = {e.name for e in response.engines if e.ok}
    terms = content_terms(response.query)
    contributors: set[str] = set()
    for result in response.results:
        sources = healthy.intersection(result.engines)
        if sources - contributors and (
            not terms or matches_topic(terms, result.title, result.snippet, result.url)
        ):
            contributors.update(sources)
            if len(contributors) >= 2:
                break
    if len(contributors) < 2:
        issues.append(
            "only one engine contributed on-topic pages"
            if contributors
            else "no engine contributed on-topic pages"
        )
    specialists = _script_engines(response.query).intersection(e.name for e in response.engines)
    failures = {e.name for e in response.engines if not e.ok and e.reason != OFF_TOPIC}
    if specialists and specialists <= failures:
        names = ", ".join(sorted(specialists))
        issues.append(
            f"all requested engines with measured coverage for this script failed ({names})"
        )
    return tuple(issues)
