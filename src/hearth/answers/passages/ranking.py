"""Lexical evidence for a passage, and marginal coverage within one excerpt."""

import math
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from heapq import heapify, heappop, heappush
from itertools import chain, pairwise

from hearth.answers.passages.announced import announced
from hearth.answers.passages.blocks import (
    Block,
    Heading,
    assemble,
    prefix,
    table_passages,
    without_captions,
)
from hearth.answers.passages.field_values import stated
from hearth.answers.passages.literal import asked_words
from hearth.answers.passages.spelling import (
    amount_pattern,
    bounded,
    grouped_digits,
    has_attached_number,
    matches_phrase,
    printed_numbers,
    substring_word,
)
from hearth.answers.passages.units import Unit, passages, units
from hearth.answers.passages.value_runs import value_runs
from hearth.answers.passages.wanted import DATE_TERM, date_pattern
from hearth.reply_memo import per_reply, per_reply_by_identity
from hearth.search.features import quoted_phrases
from hearth.text.match_text import compatible
from hearth.text.words import WORD_OR_MARK, script_words, tokens

# Split camel case before folding case. Word boundaries already separate dots and dashes.
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_ACRONYM = re.compile(r"([A-Z])([A-Z][a-z])")
_LINK = re.compile(r"\[([^\[\]]*)\]\([^\s()]*\)")
_CUT_LINK = re.compile(r"\]\(https?://\S*")
_QUERY_HELPERS = {
    "can",
    "could",
    "does",
    "do",
    "did",
    "should",
    "would",
    "which",
    "who",
    "where",
    "my",
    "there",
    "you",
    "your",
}


# Strip the direction itself before checking whether the sentence adds any facts.
_TABLE_POINTER = re.compile(
    r"\b(?:(?:is|are|was|were|can be) (?:shown|listed|given|found) in|see|consult|refer to)"
    r" (?:[\w-]+ ){0,4}(?:table|schedule)\b(?: (?:above|below|\d+))?",
    re.I,
)


_MONEY = re.compile(r"[$€£¥]\s?(\d+)")
_QUOTED_PHRASE = re.compile(r'"[^"]{3,}"')
_CURRENCY = re.compile(r"[$€£¥]\s?$")
_REFERENCE = re.compile(
    r"\b(?:figure|fig\.|table|section|chapter|exhibit|appendix|panel)\s+[a-z]?\d+(?:\.\d+)*[a-z]?\b"
)


def _plain(text: str) -> str:
    text = compatible(text)
    if text.isdecimal():
        return text
    if "](" in text:
        # A note mark set against a word ("weight[4](...)") is not part of that word.
        text = _LINK.sub(r" \1 ", text)
        # A link split for size leaves its address behind; the words encoded in it
        # ("Saturday%2C+November+28") are not the page's text. A calendar link's
        # address outranked Pike Place Market's own times (2026-11-26).
        text = _CUT_LINK.sub(" ", text)
    if not text.islower():
        text = _ACRONYM.sub(r"\1 \2", _CAMEL.sub(r"\1 \2", text))
    return text.casefold().replace(r"\_", " ").replace("_", " ")


def _pattern(query: str) -> re.Pattern[str]:
    plain = _plain(query)
    runs: list[str] = []
    if substring_word(plain):
        words = asked_words(plain)
        runs = [w for w in words if substring_word(w)]
        plain = " ".join(w for w in words if not substring_word(w))
    # The shared tokenizer preserves C++ and dotted names. Also search the component words,
    # except a short number: "10" of "10-Q" matched milestone 10 in a filing's tables.
    parts = {w for w in tokens(re.sub(r"[.-]", " ", plain)) if not (w.isdecimal() and len(w) < 3)}
    terms = set(tokens(plain)) | parts
    terms.update(w for w in script_words(plain) if not w.isascii())
    terms -= _QUERY_HELPERS
    if not terms and not runs:
        return re.compile(r"(?!)")
    ordered = sorted(terms, key=lambda w: (-len(w), w))
    # A word of a script written without spaces sits inside a run of letters ("地址" in
    # "大厅地址"): it needs no word boundary, which a spaced word does. A vowel sign is part
    # of a Hindi word: "कर" is not a word of "करें".
    # Match each printed run as a contiguous substring, never as scattered bigrams.
    bare = [
        amount_pattern(w) or re.escape(w) for w in sorted(set(runs), key=lambda w: (-len(w), w))
    ]
    spaced = [re.escape(w) for w in ordered if not substring_word(w)]
    edge = WORD_OR_MARK if not plain.isascii() else r"\w"
    around = bounded("|".join(spaced), left=edge, right=edge)
    return re.compile("|".join(([around] if spaced else []) + bare))


type Terms = frozenset[str]


@dataclass(frozen=True, slots=True)
class Hit:
    terms: Terms
    quality: float
    occurrences: tuple[str, ...]


_EMPTY = Hit(frozenset(), 0.0, ())


@per_reply
def lexical_matcher(
    query: str,
    required: re.Pattern[str] | None = None,
    printed: Sequence[str] = (),
    wanted: re.Pattern[str] | None = None,
) -> Callable[[str], Hit]:
    """`wanted` is a kind of value the query asks for. It adds a feature to a passage that
    already matches and never makes a match of its own."""
    query = re.sub(r"(?i)(?:^|\s)(?:site|inurl|filetype|ext):\S+", " ", query)
    words = grouped_digits(query)
    numbers = any(c.isdecimal() for c in words)
    for phrase in printed:
        words = words.replace(phrase, " ")
    pattern = _pattern(words)
    amounts = frozenset(w for w in asked_words(words) if w.isdecimal()) if numbers else frozenset()
    # "Figure 9" names one figure; its number alone is too short a word to be matched.
    named = (m[0] for m in _REFERENCE.finditer(_plain(query)))
    phrases = tuple(dict.fromkeys(p for p in (*quoted_phrases(_plain(query)), *named) if p.strip()))

    query_pairs = set(pairwise(pattern.findall(_plain(words))))
    # "401(k)" names a plan; "$401" in a table is an amount. A number the question does
    # not write as money does not match money (irs.gov Publication 15-T, 2026-11-26).
    money = {m[1] for m in _MONEY.finditer(grouped_digits(_plain(query)))}

    def counted(text: str, m: re.Match[str], word: str) -> bool:
        return not (
            word.isdecimal()
            and word not in money
            and _CURRENCY.search(text, max(0, m.start() - 2), m.start())
        )

    @cache
    def match(text: str) -> Hit:
        references = (
            tuple(m[0].casefold() for m in required.finditer(compatible(text))) if required else ()
        )
        if required and not references:
            return _EMPTY
        # A photo caption repeats the product name once per photo. It is never the answer,
        # and it outranked a listing's own price lines (cars.com results, 2026-11-25).
        plain = _plain(without_captions(text))
        attached = numbers and has_attached_number(plain)
        if numbers and not attached:
            # Keep the punctuation inside a literal such as "1.20元". Read its numeric
            # spelling separately when the question also names an amount.
            plain = grouped_digits(plain)
        found = [(m, m[0]) for m in pattern.finditer(plain)]
        if amounts and attached:
            found = [(m, word) for m, word in found if word not in amounts]
            found.extend(printed_numbers(plain, amounts))
            found.sort(key=lambda hit: hit[0].start())
        found = [(m, w) for m, w in found if counted(plain, m, w)]
        quoted = tuple(f'"{p}"' for p in phrases if matches_phrase(plain, p, amounts=attached))
        if not found and not references and not quoted:
            return _EMPTY
        occurrences = tuple(w for _, w in found) + quoted + references
        if wanted and wanted.search(plain):
            occurrences += (DATE_TERM,)
        # Nearby terms in the caller's order distinguish an explanation of a concept
        # from unrelated mentions scattered down a long list of links.
        pairs = {(a, b) for (m, a), (n, b) in pairwise(found) if n.start() - m.end() <= 24}
        proximity = 1 + 0.15 * min(4, len(query_pairs & pairs))
        visible = min(1, 0.2 + len(plain) / max(1, len(text)))
        # Bare labels can name a topic with very little information about it.
        substance = 0.55 + 0.45 * min(1, len(plain.split()) / 12)
        return Hit(frozenset(occurrences), proximity * visible * substance, occurrences)

    return match


def _pointer_words(text: str) -> set[str]:
    # Single-digit measurements are still facts even though the ranker ignores short tokens.
    return set(tokens(_plain(text))).union(re.findall(r"\b\d\b", text))


def _table_pointer_only(block: Block, query_words: set[str]) -> bool:
    if block.kind != "prose" or not (pointer := _TABLE_POINTER.search(block.text)):
        return False
    subject = block.text[: pointer.start()] + " " + block.text[pointer.end() :]
    # A cross-reference repeating the question does not supply the requested cell.
    # Keep sentences that also state a value, condition, or other new information.
    return _pointer_words(subject) <= query_words and not re.search(r"[$€£¥%]", subject)


def answering_rows(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Split each table that cannot fit; keep the rows that say most about the question."""
    match = lexical_matcher(query)

    def words(row: Block) -> frozenset[str]:
        # "example.com" counts as both of its words, so a row naming only ".com" compares.
        return frozenset(w for term in match(row.text).terms for w in re.findall(r"[^\W_]+", term))

    result: list[Block] = []
    for rows in table_passages(page, limit):
        if len(rows) > 1:
            named = {words(row) for row in rows}
            # A word shared by every row (a column label, ".com") makes each row a match.
            # A row naming fewer of the question's words than another row adds nothing.
            best = {found for found in named if not any(found < other for other in named)}
            result.extend(row for row in rows if words(row) in best)
        else:
            result.extend(rows)
    return tuple(result)


_QUANTITY = re.compile(r"[$€£¥]\s*\d|\d\s*%")
_SUMMARY_WINDOW = 1800


def supporting_facts(
    page: tuple[Block, ...], focused: tuple[Block, ...], query: str, limit: int
) -> tuple[Block, ...]:
    """Keep distinct quantified claims in the lead of a selected summary table."""
    table = focused[0]
    if table.kind != "table":
        return focused
    match = lexical_matcher(query)
    # A single row already identifies one answer. A nearby value for a different
    # column or scope (such as a headline about another cohort) can muddy it.
    fields = sum(
        bool(_QUANTITY.search(line) and match(line).terms)
        for line in table.text.splitlines()
        if line.startswith("|")
    )
    if fields < 2:
        return focused
    missing = match(query).terms - match(assemble(focused)[0]).terms
    if not missing:
        return focused
    candidates = []
    query_words = _pointer_words(query)
    for block in page:
        if block.start >= table.start:
            break
        if (
            table.start - block.start <= _SUMMARY_WINDOW
            and block.kind == "prose"
            and block.path == table.path
            and _QUANTITY.search(_plain(block.text))
            and not _table_pointer_only(block, query_words)
        ):
            terms = match(block.text).terms
            additions = {term for term in terms & missing if not term.isdecimal()}
            if len(terms) >= 2 and additions:
                candidates.append((block, additions, len(terms)))
    visible = focused
    for block, additions, _ in sorted(
        candidates, key=lambda item: (-len(item[1]), -item[2], item[0].start)
    ):
        if not missing & additions:
            continue
        trial = tuple(sorted((*visible, block), key=lambda b: b.start))
        if len(assemble(trial)[0]) <= limit:
            visible = trial
            missing -= additions
    return visible


def coverage(focused: Sequence[Block], query: str) -> frozenset[str]:
    """Question terms a focused answer covers, with its headings and stated values."""
    match = lexical_matcher(query)
    text = assemble(focused)[0]
    return (match(text).terms | stated(text)) & match(query).terms


# Words that ask for a list ("top 10 holdings", "list of topics") rather than name a fact.
_LIST_CUES = frozenset(
    ("list", "lists", "top", "first", "all", "every", "largest", "biggest", "leading")
)


def competing_passages(
    page: tuple[Block, ...],
    focused: tuple[Block, ...],
    query: str,
    limit: int,
    *,
    listed: bool = False,
) -> tuple[Block, ...]:
    """Return rankable source blocks when they offer stronger evidence than a focused answer."""
    # Any focused form can be incidental: a table row, or lines read as label and value
    # (a list of abbreviations has that shape) that only name words of the question.
    match = lexical_matcher(query)
    asked = match(query).terms
    covered = coverage(focused, query)
    if listed:
        # The rows of the list asked for answer its cue words.
        covered |= asked & _LIST_CUES
    missing = asked - covered
    if not missing:
        return ()
    # A long table can contain a stronger individual row even when it cannot fit whole.
    ranked_page = chain.from_iterable(table_passages(page, limit))
    query_words = _pointer_words(query)
    elsewhere: set[str] = set()
    for block in ranked_page:
        context = prefix(None, block)
        if len(block.text) + len(context) > limit or not (body := _hit(block, match).terms):
            continue
        if _table_pointer_only(block, query_words):
            continue
        # A heading can identify a passage when the body supplies part of the answer.
        terms = body | match(context).terms
        elsewhere.update(terms & missing)
        # Prefer a passage with broader coverage, or several passages when the
        # terms the row leaves unanswered outnumber the terms it does answer.
        if len(terms & asked) > len(covered) or len(elsewhere) > len(covered):
            return page
    return ()


@dataclass(frozen=True, slots=True)
class Evidence:
    body: list[Terms]
    weights: dict[str, float]
    headings: dict[int, float]
    hits: list[Hit]


def _hit(block: Block, match: Callable[[str], Hit]) -> Hit:
    if block.path and block.text:
        heading = block.path[-1]
        if heading.list_heading and block.word_start == heading.word_start + heading.words:
            # A list-wrapped heading identifies the first value, even when it is just a number.
            return match(heading.title + " " + block.text)
    hit = match(block.text)
    if hit.terms or not block.path or not block.path[-1].table:
        return hit
    # A column label can identify the requested field even when its values are just numbers.
    label = match(block.path[-1].title)
    return Hit(label.terms, 0.4 * label.quality, label.occurrences)


def _spoken_for(
    page: tuple[Block, ...], hits: list[Hit], match: Callable[[str], Hit]
) -> dict[int, Hit]:
    """Opening paragraphs whose section heading names what their own words never do.

    "Civic charter" over "In 1907 three boatmen opened ..." answers the question the
    heading names. One shared word is too little to say so.
    """
    sections: dict[Heading, list[int]] = {}
    for i, block in enumerate(page):
        if block.path and not block.path[-1].table and not block.path[-1].caption:
            sections.setdefault(block.path[-1], []).append(i)
    found = {}
    for heading, indices in sections.items():
        named = match(heading.title).terms - {DATE_TERM}
        if len(named) < 2 or any(named & hits[i].terms for i in indices):
            continue
        opening = (i for i in indices if page[i].kind == "prose" and page[i].words >= 8)
        if (first := next(opening, None)) is not None:
            found[first] = match(f"{heading.title} {page[first].text}")
    return found


def _carried(page: tuple[Block, ...], hits: list[Hit], match: Callable[[str], Hit]) -> list[Hit]:
    """A run of short values opening a section is named by the section's heading."""
    result = list(hits)
    for start, found in _spoken_for(page, hits, match).items():
        result[start] = found
    for start, run in value_runs(page).items():
        block = page[start]
        if any(hits[k].terms for k in run) or not block.path:
            continue
        if start and page[start - 1].path == block.path and page[start - 1].text:
            continue
        # "#### Clinic hours" over "Monday / 8 a.m. - 12 a.m. / ...": the heading is the
        # only text that can match, and the lines below it are the answer.
        result[start] = match(block.path[-1].title)
    return result


def _evidence(
    page: tuple[Block, ...],
    match: Callable[[str], Hit],
    corpus: tuple[int, Counter[str]] | None = None,
) -> Evidence:
    hits = _carried(page, [_hit(b, match) for b in page], match)
    body = [hit.terms for hit in hits]
    size, df = (
        corpus if corpus is not None else (len(page), Counter(w for terms in body for w in terms))
    )
    # Scope includes descendants. A title spanning most blocks contributes no evidence,
    # even when most of those blocks are several heading levels below it.
    scopes = Counter(h.number for block in page for h in block.path)
    leaves = {block.path[-1] for block in page if block.path}
    local = {
        h.number: terms
        for h in leaves
        if scopes[h.number] <= len(page) / 2 and (terms := match(h.title).terms)
    }
    words = set(df).union(*local.values())
    weights = {w: 0.35 + math.sqrt(math.log1p((size - df[w] + 0.5) / (df[w] + 0.5))) for w in words}
    # A literal phrase is a separately coverable feature even after its words have appeared.
    for word in weights:
        if word.startswith('"'):
            weights[word] *= 1 + min(3, len(word.split()) / 2)
    headings = {n: sum(weights[w] for w in sorted(terms)) for n, terms in local.items()}
    return Evidence(body, weights, headings, hits)


@dataclass(frozen=True, slots=True)
class Candidate:
    unit: Unit
    section: int
    terms: tuple[str, ...]
    weight: float
    score: float
    start: int


def _scorer(page: tuple[Block, ...], evidence: Evidence) -> Callable[[Unit], Candidate]:
    @cache
    def support(hits: tuple[Hit, ...], words: int) -> tuple[tuple[str, ...], float, float, float]:
        counts = Counter(w for hit in hits for w in hit.occurrences)
        terms = tuple(sorted(counts))
        weight = sum(evidence.weights[w] for w in terms)
        # Saturating term frequency, with mild length normalization around a prose
        # paragraph: a list with scattered keywords competes with a focused explanation.
        norm = 0.75 + 0.25 * words / 75
        support = sum(evidence.weights[w] * 2 * counts[w] / (counts[w] + norm) for w in terms)
        return terms, weight, support, sum(hit.quality for hit in hits) / len(hits)

    def score(unit: Unit) -> Candidate:
        i = unit.indices[0]
        first = page[i]
        hits: tuple[Hit, ...]
        if len(unit.indices) == 1:
            hits, words = (evidence.hits[i],), first.words
        else:
            hits = tuple(evidence.hits[j] for j in unit.indices if evidence.body[j])
            words = sum(page[j].words for j in unit.indices)
        terms, weight, body, quality = support(hits, words)
        section = first.path[-1].number if first.path else 0
        context = evidence.headings.get(section, 0.0)
        # A local heading corroborates a body hit. It cannot create one or dominate it.
        if context:
            h = first.path[-1]
            distance = first.word_start - h.word_start - h.words
            context /= 1 + distance / 35
        start = (
            first.start
            if evidence.body[i]
            else next(page[j].start for j in unit.indices if evidence.body[j])
        )
        return Candidate(
            unit, section, terms, weight, (body + 0.4 * min(weight, context)) * quality, start
        )

    return score


def list_introductions(
    page: tuple[Block, ...], ranked: Sequence[Candidate], evidence: Evidence
) -> list[Candidate]:
    """Let an introduction bid for its list on its own words, not those of nearby hits."""
    singles = {c.unit.indices[0] for c in ranked if len(c.unit.indices) == 1}
    eligible = {i for c in ranked for i in c.unit.indices if i not in singles and evidence.body[i]}
    score = _scorer(page, evidence)
    extra = [
        score(Unit((i,), list_continuation=True))
        for i in sorted(eligible)
        if next(announced(page, i), None) is not None
    ]
    return sorted((*ranked, *extra), key=lambda c: -c.score) if extra else list(ranked)


def _unique(page: tuple[Block, ...], candidates: Iterable[Unit]) -> Iterator[Unit]:
    """The first identical passage in a section has at least as much heading support."""
    seen: set[tuple[str, ...]] = set()
    section = 0
    for unit in candidates:
        first = page[unit.indices[0]]
        # Copies of one table in a section (irs.gov Publication 15-T prints a wage table
        # per pay period) repeat the same rows under the same column labels.
        outline = [h for h in first.path if not h.table and not h.caption]
        current = outline[-1].number if outline else 0
        if current != section:
            seen.clear()
            section = current
        labels = tuple(h.line for h in first.path if h.table)
        key = (*labels, *(page[i].text for i in unit.indices))
        if key not in seen:
            seen.add(key)
            yield unit


def rank(
    page: tuple[Block, ...],
    query: str,
    limit: int,
    copies: dict[int, str],
    *,
    required: re.Pattern[str] | None = None,
    phrases: bool = False,
) -> tuple[list[Candidate], Evidence]:
    # Only the passages a reply shows use phrase-only matching and the asked kind of value.
    # A focused answer is compared with competing passages by their words, as before.
    printed = _printed_phrases(page, query) if phrases else ()
    wanted = date_pattern(query) if phrases else None
    match = lexical_matcher(query, required, printed, wanted)
    return _rank(page, _page_evidence(page, match), limit, copies)


@per_reply_by_identity
def _page_evidence(page: tuple[Block, ...], match: Callable[[str], Hit]) -> Evidence:
    return _evidence(page, match)


def _printed_phrases(page: tuple[Block, ...], query: str) -> tuple[str, ...]:
    """The quoted phrases of the query that the page prints as phrases.

    Such a phrase is matched only as a phrase: "artificial intelligence" matched FISA
    bills on "intelligence" alone (api.congress.gov, 2026-11-26). A phrase the page never
    prints keeps its words: on the public pairs, requiring every quoted phrase lost 2.8
    points of quotes held on pages longer than the budget.
    """
    if '"' not in query:
        return ()
    text = _plain(" ".join(block.text for block in page))
    found = []
    for match in _QUOTED_PHRASE.finditer(query):
        phrase = _plain(match[0].strip('"'))
        if len(phrase.split()) > 1 and matches_phrase(
            text, phrase, amounts=has_attached_number(text)
        ):
            found.append(match[0])
    return tuple(found)


def rank_collection(
    pages: Sequence[tuple[Block, ...]],
    query: str,
    limit: int,
    *,
    normalize: Callable[[str], str] | None = None,
) -> list[tuple[list[Candidate], Evidence]]:
    """Comparable scores across texts, with units and heading scope local to each text."""
    lexical = lexical_matcher(query)

    @cache
    def match(text: str) -> Hit:
        return lexical(normalize(text) if normalize else text)

    corpus = (
        sum(map(len, pages)),
        Counter(w for page in pages for b in page for w in _hit(b, match).terms),
    )
    return [_rank(page, _evidence(page, match, corpus), limit, {}) for page in pages]


def _rank(
    page: tuple[Block, ...], evidence: Evidence, limit: int, copies: dict[int, str]
) -> tuple[list[Candidate], Evidence]:
    if not any(evidence.body):
        return [], evidence

    @cache
    def weight(terms: Terms) -> float:
        return sum(evidence.weights[w] for w in sorted(terms))

    # Exclude weak anchors before joining short paragraphs. A structured example can
    # qualify on the combined vocabulary of its lines, including its explanation.
    patterns = set(evidence.body)
    best = max(map(weight, patterns))
    # A weak facet missing from any equally strong anchor can still add information.
    shared = frozenset.intersection(*(terms for terms in patterns if weight(terms) == best))
    floor = best / 4
    anchors = []
    for unit in units(page, evidence.body, limit):
        indices = unit.indices
        i = indices[0]
        if (
            not copies
            and len(indices) == 1
            and i
            and page[i].kind == "prose"
            and page[i].path == page[i - 1].path
            and page[i].text == page[i - 1].text
        ):
            continue
        terms = evidence.body[indices[0]]
        if len(indices) > 1:
            terms = terms.union(*(evidence.body[i] for i in indices[1:]))
        if weight(terms) >= floor or not terms.issubset(shared):
            anchors.append(unit)
    candidates = passages(page, anchors, limit, copies)
    if not copies:
        candidates = _unique(page, candidates)
    ranked = list(map(_scorer(page, evidence), candidates))
    return sorted(ranked, key=lambda c: -c.score), evidence


def _opening_priorities(ranked: Sequence[Candidate]) -> list[float]:
    """Favor the opening without overtaking a better match with 25% more body evidence."""
    priorities = []
    bounds: list[Candidate] = []
    for c in ranked:  # Descending intrinsic score, before applying the opening preference.
        priority = c.score * (1 + math.exp(-c.start / 1000))
        # Bounds have decreasing coverage and score. The last sufficiently strong
        # match is the lowest score this candidate must stay below.
        end = bisect_right(bounds, -1.25 * c.weight, key=lambda b: -b.weight)
        if end:
            ceiling = math.nextafter(bounds[end - 1].score, -math.inf)
            priority = max(c.score, min(priority, ceiling))
        priorities.append(priority)
        # At this lower score, the new bound subsumes all with equal or less coverage.
        while bounds and bounds[-1].weight <= c.weight:
            bounds.pop()
        bounds.append(c)
    return priorities


def choose[T: Candidate](
    ranked: list[T],
    weights: dict[str, float],
    take: Callable[[T], Terms],
    *,
    novelty: float = 0.75,
    answered: Iterable[str] = (),
) -> None:
    """Lazy greedy: coverage can only decrease a candidate's priority after a successful fit."""
    priorities = _opening_priorities(ranked)
    heap = [(-priorities[i], c.unit.indices[0], i) for i, c in enumerate(ranked)]
    heapify(heap)
    covered: set[str] = set(answered)
    sections: set[int] = set()
    best_shown = 0.0
    while heap:
        _, pos, i = heappop(heap)
        c = ranked[i]
        unseen = sum(weights[w] for w in c.terms if w not in covered)
        # A new facet can justify a weaker passage once. For repeats, compare intrinsic
        # relevance with the best passage actually shown, before any novelty discount.
        if not unseen and c.score < best_shown / 4:
            continue
        # Keep some value for a second explanation. New vocabulary and a fresh section
        # take precedence over another repetition of the same evidence.
        value = priorities[i] * ((1 - novelty) + novelty * unseen / c.weight)
        if c.section in sections:
            value *= 0.8
        key = (-value, pos, i)
        if heap and key > heap[0]:
            heappush(heap, key)
            continue
        if shown := take(c):
            share = sum(weights[w] for w in sorted(shown)) / c.weight
            best_shown = max(best_shown, c.score * share)
            covered.update(shown)
            sections.add(c.section)
