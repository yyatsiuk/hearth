"""Follow section boundaries when several parts of a fitting guide match a question."""

import re

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.answers.passages.page_map import MAP_CHARS
from hearth.answers.passages.ranking import Candidate, Evidence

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
    best = max(len(c.terms) for c in ranked)
    winners = {c.section for c in ranked if len(c.terms) == best}
    if best < 3 or 0 in winners:
        return (), set()
    local = [b.path[-1].number if b.path else 0 for b in page]
    prose_sections = {s for s, b in zip(local, page, strict=True) if s and ordinary_paragraph(b)}
    terms: dict[int, set[str]] = {}
    for section, hit in zip(local, evidence.body, strict=True):
        if hit:
            terms.setdefault(section, set()).update(hit)
    if len(prose_sections.intersection(terms)) < 3:
        return (), set()
    shown = {
        s for s, b in zip(local, page, strict=True) if any(h.number in winners for h in b.path)
    }
    covered = {word for section in shown for word in terms.get(section, ())}
    # A weaker passage can be the only answer to a second part of the question.
    # Keep that heading's own text; an introduction need not bring all its siblings.
    for candidate in ranked:
        if not covered.issuperset(candidate.terms):
            # Disjoint evidence signals a separate request (e.g. the procedure and
            # the publication's review date); no one topic justifies cutting the guide.
            if covered.isdisjoint(candidate.terms):
                return (), set()
            shown.add(candidate.section)
            covered.update(terms[candidate.section])
    selected = tuple(b for s, b in zip(local, page, strict=True) if s in shown)
    omitted = set(terms).difference(shown, {0})
    # Keep small guides whole. A cut needs to save at least a page map's worth of
    # reading, and genuinely weaker sections; equally broad matches all stay.
    saved = sum(len(b.text) for s, b in zip(local, page, strict=True) if s not in shown)
    return (selected, omitted) if omitted and saved >= MAP_CHARS else ((), set())
