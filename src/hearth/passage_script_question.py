"""Find expressions shared by a running CJK question and the headings or text of a page."""

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import islice

from hearth.engine.content import _CJK
from hearth.passage_blocks import Block, Heading, assemble, blocks, table_rows, without_captions
from hearth.passage_budget import Budget
from hearth.passage_excerpt import Excerpt, Selection
from hearth.passage_literal import text_read
from hearth.passage_more import matching_sections
from hearth.passage_page_map import MAP_CHARS
from hearth.passage_question_words import content_query
from hearth.sections import strip_links

_SCRIPT = re.compile(_CJK.pattern + "+")
_LATIN = re.compile(r"(?:--|\.)?[a-z0-9]+(?:[.+_-][a-z0-9]+)*(?:\+\+)?", re.I)
# Particles and question endings are common even in paragraphs about other subjects.
_GRAMMAR = re.compile(
    r"でしょうか|もらえますか|ましたか|ですか|ますか|ください|教えて|どんな|どの|この|その|"
    r"どうして|なぜ|について|如果|請問|请问|什麼|什么|是否|어떻게|나요|까요|습니까"
)
_WHO = re.compile("誰|だれ|どなた|谁|누가|누구")
_SUBJECT_MARKERS = ("は", "が", "은", "는", "이", "가", "是", "為", "为")
_ASKED_UNIT = re.compile(r"(?:何|幾|几|多少|몇)\s*([a-z%°µμ]+(?:/[a-zµμ]+)*)", re.I)


def _features(text: str) -> set[str]:
    words = set(_LATIN.findall(text.casefold()))
    for run in _SCRIPT.findall(text):
        for size in (2, 3):
            words.update(run[i : i + size] for i in range(len(run) + 1 - size))
    return words


def _owner(b: Block) -> Heading | None:
    return next((h for h in reversed(b.path) if not h.table and not h.caption), None)


def _readable(b: Block) -> bool:
    return bool(re.search(r"\w", strip_links(without_captions(b.text), keep_labels=False)))


@dataclass(frozen=True)
class _Match:
    index: int
    owner: Heading | None
    hits: set[str]
    score: float
    values: frozenset[str]


def _rank(page: tuple[Block, ...], query: str, words: set[str], native: set[str]) -> list[_Match]:
    readable = [i for i, block in enumerate(page) if _readable(block)]
    bodies = {i: words & _features(text_read(page[i].text)) for i in readable}
    owners = {i: _owner(page[i]) for i in readable}
    titles = {
        h: words & _features(text_read(h.title)) if h else set() for h in set(owners.values())
    }
    df = Counter(w for i, hit in bodies.items() for w in hit | titles[owners[i]])
    weights = {
        w: (0.3 if re.fullmatch(r"[ぁ-ゖ]+", w) else 1) * math.log1p(len(readable) / (1 + df[w]))
        for w in words
    }

    def weight(hits: set[str]) -> float:
        return sum(weights[w] for w in sorted(hits))

    # Preserve the grammatical relation removed from the search words. A direct
    # statement using the question's subject marker beats a compound mentioning it.
    predicates = {
        h: next((h.title + marker for marker in _SUBJECT_MARKERS if h.title + marker in query), "")
        for h in titles
        if h
    }
    unit = _ASKED_UNIT.search(query)
    measure = (
        re.compile(r"(\d+(?:[.,]\d+)*)\s*" + re.escape(unit[1]) + r"(?![a-z/])", re.I)
        if unit
        else None
    )
    matches = []
    scopes: dict[Heading | None, set[str]] = defaultdict(set)
    for i in readable:
        owner = owners[i]
        head = titles[owner]
        hits = bodies[i] | head
        if not (hits & native):
            continue
        # When a heading is itself inside the question, the value under it can
        # answer without repeating any of its words.
        exact = owner and owner.title in query and head & native
        score = weight(bodies[i]) + weight(head) * (2.0 if exact else 0.8)
        values: frozenset[str] = frozenset()
        if exact and owner:
            body = text_read(page[i].text)
            if (predicate := predicates[owner]) and predicate in body:
                score += weight(head)
            if measure and owner.title in body:
                values = frozenset(measure.findall(body))
        scopes[owner].update(hits)
        matches.append(_Match(i, owner, hits, score, values))
    scope_scores = {owner: weight(hits) * 0.18 for owner, hits in scopes.items()}
    return sorted(matches, key=lambda m: -(m.score + scope_scores[m.owner]))


def _lead(page: tuple[Block, ...], query: str, words: set[str]) -> list[int]:
    # A question about who did something to the page's own subject can name the
    # person differently from the page. Include its first explanatory paragraphs.
    root = next((b.path[0] for b in page if b.path), None)
    if not (root and _WHO.search(query) and words & _features(root.title)):
        return []
    opening = (
        i for i, b in enumerate(page) if root in b.path and b.kind == "prose" and _readable(b)
    )
    return [i for i in islice(opening, 2) if words & _features(text_read(page[i].text))]


def _choose(
    page: tuple[Block, ...], ranked: list[_Match], budget: Budget, native: set[str], lead: list[int]
) -> set[str]:
    best = next((m for m in ranked if budget.add(m.index)), None)
    if best is None:
        return set()
    covered = set(best.hits)
    # A definition may give both nominal and observed values. A second value in
    # the requested unit is evidence even when every question word already matched.
    if best.values:
        other = next(
            (
                m
                for m in ranked
                if m.owner == best.owner and m.values - best.values and budget.add(m.index)
            ),
            None,
        )
        if other:
            covered.update(other.hits)
    if not native <= covered and page[best.index].kind == "prose":
        for i in lead:
            budget.add(i)
    for match in ranked:
        if match.index in budget.chosen:
            covered.update(match.hits)
    # Start under the same heading; choose the passage that supplies the most
    # additional evidence. A second heading can answer a separate part.
    while len(budget.chosen) < 3:
        rest = [m for m in ranked if m.index not in budget.chosen and (m.hits - covered) & native]
        rest.sort(key=lambda m: (m.owner == best.owner, len(m.hits - covered)), reverse=True)
        extra = next((m for m in rest if budget.add(m.index)), None)
        if extra is None:
            break
        covered.update(extra.hits)
    if len(covered & native) == 1 and best.index and page[best.index].kind == "prose":
        prev = page[best.index - 1]
        if prev.kind == "prose" and _owner(prev) == best.owner and _readable(prev):
            budget.add(best.index - 1)
    return covered


def script_answer(
    markdown: str, query: str, limit: int, total: int, names: dict[int, str] | None, *, whole: bool
) -> Selection | None:
    """Two or more consecutive letters are evidence; an isolated character never is."""
    query = text_read(query)
    words = _features(_GRAMMAR.sub(" ", content_query(query)))
    native = {w for w in words if _SCRIPT.fullmatch(w)}
    if not native:
        return None
    room = min(MAP_CHARS, limit)
    page = tuple(
        row
        for b in blocks(markdown, room)
        for row in (table_rows(b) if b.kind == "table" else (b,))
    )
    ranked = _rank(page, query, words, native)
    if not ranked:
        return None
    if whole:
        return Selection(Excerpt(markdown, True, total, total, ()), page)
    budget = Budget(page, room)
    covered = _choose(page, ranked, budget, native, _lead(page, query, words))
    if not budget.chosen:
        return None
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    seen = {_owner(b) for b in visible}
    omitted = {m.index for m in ranked if m.owner not in seen}
    more, count = matching_sections(page, omitted, names) if omitted else ((), 0)
    excerpt = Excerpt(
        text, True, shown, total, more, more_sections=count, weak=not words <= covered
    )
    return Selection(excerpt, visible)
