"""When nothing matches: the titles read that come closest to the query, so it can be rephrased.

"registered nurse new graduate", "new graduate nurse" and "nurse residency" each ended with
one line and no hint on 2026-11-26 while the pages read held "New Grad RN Resident". Titles
rank by the query words they hold, then by words that share a stem of five letters
("weaver" and "weaving"), then by shared letter triples, so five come back even when none
holds a query word.
"""

from collections.abc import Sequence

from hearth.offers.jobs.contracts import Job
from hearth.offers.jobs.levels import head_noun
from hearth.offers.jobs.text import query_words, title_key, words

_COUNT = 5
_STEM = 5


def _triples(text: str) -> set[str]:
    joined = f" {text} "
    return {joined[i : i + 3] for i in range(len(joined) - 2)}


def _score(wanted: tuple[str, ...], title: str) -> tuple[int, int, float]:
    have = words(title)
    shared = sum(1 for w in wanted if w in have)
    stems = {w[:_STEM] for w in have if len(w) >= _STEM}
    near = sum(1 for w in wanted if w not in have and len(w) >= _STEM and w[:_STEM] in stems)
    mine, theirs = _triples(" ".join(wanted)), _triples(" ".join(have))
    overlap = len(mine & theirs) / len(mine | theirs) if mine and theirs else 0.0
    return shared, near, overlap


def closest(query: str, jobs: Sequence[Job]) -> tuple[tuple[str, str], ...]:
    """Up to five distinct titles read that hold the query's head noun, closest first."""
    wanted = query_words(query)
    noun = head_noun(query)
    seen: dict[str, tuple[str, str]] = {}
    for job in jobs:
        head = job.postings[0]
        if noun is not None and noun not in words(head.title):
            continue
        seen.setdefault(title_key(head.title), (head.title, head.source))
    ranked = sorted(seen.values(), key=lambda item: _score(wanted, item[0]), reverse=True)
    return tuple(ranked[:_COUNT])
