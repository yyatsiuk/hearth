"""Follow section boundaries when several parts of a fitting guide match a question."""

import math
import re
from collections import Counter
from dataclasses import replace

from hearth.answers.passages.blocks import Block, Heading, assemble, is_list_item
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.literal import text_read
from hearth.answers.passages.page_map import MAP_CHARS
from hearth.answers.passages.ranking import Candidate, Evidence, lexical_matcher
from hearth.answers.passages.wanted import DATE_TERM

_LINKS = re.compile(r"!?\[[^\]\n]*\](?:\([^()\n]*\)|\[[^\]\n]*\])?|https?://\S+")
_WORD = re.compile(r"[^\W\d_]+")


def ordinary_paragraph(block: Block) -> bool:
    if block.kind != "prose" or is_list_item(block.text) or block.words < 3:
        return False
    # A link label can look like a complete sentence. Require prose outside the links.
    prose = _LINKS.sub("", block.text).rstrip().rstrip("\"'\u2019\u201d)]*_")
    return prose.endswith((".", "?", "!")) and len(_WORD.findall(prose)) >= 3


def example_section(page: tuple[Block, ...], best: Candidate) -> tuple[tuple[int, ...], ...]:
    """A worked example or configuration can supply the value in its code or surrounding prose."""
    path = page[best.unit.indices[0]].path
    heading = next((h for h in reversed(path) if not h.caption and not h.table), None)
    if heading is None:
        return ()
    group = tuple(i for i, block in enumerate(page) if heading in block.path)
    if len(group) == len(page) or not any(page[i].kind == "code" for i in group):
        return ()
    # Budget.add admits the complete section atomically, then ordinary matches fill the rest.
    return (group,)


def strongest_sections(
    page: tuple[Block, ...], ranked: list[Candidate], evidence: Evidence
) -> tuple[tuple[Block, ...], set[int]]:
    """Keep all sections tied on joint passage coverage, including their subsections."""
    if not ranked or any(b.kind != "prose" or any(h.caption for h in b.path) for b in page):
        return (), set()
    # A heading's words alone do not identify its body. Compare how many distinct
    # query words occur together in a passage, never spread throughout a long section.
    # The asked kind of value (a date) is not one of the query's words.
    words = [set(c.terms) - {DATE_TERM} for c in ranked]
    best = max(map(len, words))
    winners = {c.section for c, held in zip(ranked, words, strict=True) if len(held) == best}
    if best < 3 or 0 in winners:
        return (), set()
    local = [b.path[-1].number if b.path else 0 for b in page]
    prose_sections = {s for s, b in zip(local, page, strict=True) if s and ordinary_paragraph(b)}
    terms: dict[int, set[str]] = {}
    for section, hit in zip(local, evidence.body, strict=True):
        if found := hit - {DATE_TERM}:
            terms.setdefault(section, set()).update(found)
    if len(prose_sections.intersection(terms)) < 3:
        return (), set()
    shown = {
        s for s, b in zip(local, page, strict=True) if any(h.number in winners for h in b.path)
    }
    covered = {word for section in shown for word in terms.get(section, ())}
    # A weaker passage can be the only answer to a second part of the question.
    # Keep that heading's own text; an introduction need not bring all its siblings.
    for candidate, held in zip(ranked, words, strict=True):
        if not covered.issuperset(held):
            # Disjoint evidence signals a separate request (e.g. the procedure and
            # the publication's review date); no one topic justifies cutting the guide.
            if covered.isdisjoint(held):
                return (), set()
            shown.add(candidate.section)
            covered.update(terms[candidate.section])
    selected = tuple(b for s, b in zip(local, page, strict=True) if s in shown)
    omitted = set(terms).difference(shown, {0})
    # Keep small guides whole. A cut needs to save at least a page map's worth of
    # reading, and genuinely weaker sections; equally broad matches all stay.
    saved = sum(len(b.text) for s, b in zip(local, page, strict=True) if s not in shown)
    return (selected, omitted) if omitted and saved >= MAP_CHARS else ((), set())


def broad_context(wide: Selection, query: str, limit: int) -> Selection | None:
    """For a paraphrase, show section introductions and passages with rarer related words."""
    page = wide.visible
    if not page or wide.earlier or wide.excerpt.omitted_rows or wide.excerpt.omitted_items:
        return None
    # Related word forms can share their first five letters even when exact matches are scarce.
    # Short terms (e.g. Go) match a complete word, without stemming.
    plain = " ".join(_WORD.findall(text_read(query).casefold()))
    roots = {w[:5] for w in lexical_matcher(plain)(plain).terms if len(w) >= 2}
    hits = [{w[:5] for w in _WORD.findall(text_read(b.text).casefold())} & roots for b in page]
    counts = Counter(w for hit in hits for w in hit)
    weights = {w: math.log((1 + len(page)) / (1 + count)) for w, count in counts.items()}
    scores = [
        sum(weights[w] for w in sorted(hit)) / math.sqrt(1 + len(b.text) / 600)
        for b, hit in zip(page, hits, strict=True)
    ]
    leads: dict[tuple[Heading, ...], int] = {}
    for i, block in enumerate(page):
        if scores[i] <= 0:
            continue
        if block.kind == "prose" and block.words >= 4 and not block.text.startswith(("[", "<!--")):
            leads.setdefault(block.path, i)
    budget = Budget(page, limit)
    ranked = sorted(range(len(page)), key=lambda i: (-scores[i], page[i].kind != "prose"))
    if scores[ranked[0]] > 0:
        budget.add(ranked[0])
    if len(leads) > 1:
        # Short introductions give several sections a chance when the wording is inconclusive.
        for i in sorted(leads.values(), key=lambda i: len(page[i].text)):
            if budget.remaining <= limit // 2:
                break
            budget.add(i)
    reserved = set(budget.chosen)
    for i in ranked:
        if scores[i] <= 0:
            break
        if i not in reserved:
            budget.add(i)
    if not budget.chosen:
        return None
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    excerpt = replace(wide.excerpt, text=text, shown_words=shown, budget_limited=True)
    return Selection(excerpt, visible)
