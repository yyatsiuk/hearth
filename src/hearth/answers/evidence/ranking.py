"""Score evidence across a result set using its vocabulary and source order."""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import batched

from hearth.answers.evidence.headed import headed_first
from hearth.answers.evidence.names import standings
from hearth.answers.evidence.official import publisher
from hearth.answers.evidence.query import (
    VERSION,
    Question,
    answer_signal,
    flags,
    parse,
    words,
)
from hearth.answers.evidence.sources import Source
from hearth.answers.evidence.values import (
    Amount,
    Figure,
    FigureValue,
    amount_request,
    figure_target,
    has_amount,
)
from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.ranked_matches import body_matches
from hearth.answers.passages.ranking import (
    Candidate,
    Evidence,
    Terms,
    list_introductions,
    rank_collection,
)
from hearth.answers.passages.tables import Question as TableQuestion
from hearth.answers.passages.tables import row_priority
from hearth.answers.passages.units import Unit
from hearth.answers.passages.wanted import DATE_TERM
from hearth.engine.content import word_count
from hearth.search.result_copies import page_key


@dataclass(frozen=True, slots=True)
class Offer(Candidate):
    source: int
    snippet: bool
    hits: Sequence[Terms]
    figures: tuple[FigureValue, ...] = ()
    answer: bool = False
    primary: bool = False


def _field(text: str) -> tuple[Block, ...]:
    return (Block(text, "prose", 0, 0, word_count(text), (), source=text),) if text else ()


type Ranking = tuple[list[Candidate], Evidence]


def _weights(ranked: Sequence[Ranking]) -> dict[str, float]:
    # Count distinct matches per passage. Long lists of off-topic blocks carry no
    # information about which question words distinguish the plausible answers.
    passages = [ts for j, (_, ev) in enumerate(ranked) if j % 3 != 2 for ts in ev.body if ts]
    counts = Counter(t for terms in passages for t in terms)
    terms = {t for _, ev in ranked for t in ev.weights}

    def multiplier(term: str) -> int:
        # Years, measures and numbered editions distinguish otherwise identical descriptions.
        if any(ch.isdigit() for ch in term) or re.fullmatch(
            r"(?=[ivx]{2,}$)x{0,3}(?:ix|iv|v?i{0,3})", term
        ):
            return 3
        return 2 if term == DATE_TERM else 1

    return {
        t: (0.5 + math.log((len(passages) + 1) / (counts[t] + 1))) * multiplier(t) for t in terms
    }


_CURRENT = re.compile(r"\b(?:current|latest|stable)\b", re.I)
_LINK = re.compile(r"\[([^\[\]]*)\]\([^()\s]*\)")


def _shingles(text: str) -> set[tuple[str, str, str]]:
    tokens = words(_LINK.sub(r"\1", text)).split()
    return set(zip(tokens, tokens[1:], tokens[2:], strict=False))


def _coverage(terms: Sequence[str], weights: dict[str, float]) -> float:
    values = [weights[t] for t in terms]
    return sum(values) + 1.5 * max(values, default=0.0)


def _lead(page: Sequence[Block]) -> int | None:
    # Isolated heading paths and image markup often precede the first actual statement.
    return next(
        (
            i
            for i, b in enumerate(page[:10])
            if b.text.strip() and not b.text.startswith(("<", "![", "[!", "[ ]", "---"))
        ),
        None,
    )


@dataclass(frozen=True, slots=True)
class Page:
    number: int
    source: Source
    evidence: Evidence
    subject: Terms
    question: Question
    weights: dict[str, float]
    standing: float = 1.0

    @property
    def prior(self) -> float:
        adapter = 1.65 if self.source.adapter else 1
        return (1 + 1.8 / (1 + self.number)) * adapter * self.standing

    def offer(self, unit: Unit, terms: tuple[str, ...], score: float) -> Offer:
        block = self.source.page[unit.indices[0]]
        section = block.path[-1].number if block.path else 0
        return Offer(
            unit,
            section,
            terms,
            sum(self.weights[t] for t in terms),
            score,
            block.start,
            self.number,
            False,
            self.evidence.body,
        )


def _openings(page: Page) -> list[Offer]:
    blocks = page.source.page
    # Reference articles can place a summary table before their introductory definition.
    intro = next(
        (
            j
            for j, b in enumerate(blocks[:160])
            if b.kind == "prose" and b.text.startswith("**") and b.words >= 10 and len(b.path) <= 1
        ),
        None,
    )
    choices = []
    for index in dict.fromkeys((_lead(blocks), intro)):
        if index is None:
            continue
        b = blocks[index]
        terms = tuple(sorted(page.subject | page.evidence.body[index]))
        if terms:
            score = _coverage(terms, page.weights) * (1.0 if page.number < 2 else 0.65)
            if page.question.release and VERSION.search(
                " ".join([b.text, *(h.title for h in b.path)])
            ):
                # A release heading can consist entirely of the requested value.
                # The source rank is already in the prior for every opening.
                score = 3 * _coverage(terms, page.weights)
                if any(VERSION.fullmatch(h.title.strip()) for h in b.path):
                    score *= 2
            signal = answer_signal(
                page.question.asked, page.question.date, b.text, page.question.place
            )
            choices.append(page.offer(Unit((index,)), terms, page.prior * score * signal))
    return choices


def _examples(page: Page, ranked: Sequence[Candidate]) -> Iterator[Candidate]:
    for c in ranked:
        yield c
        # The sentence introducing an example or explaining its result can
        # answer a question even when the whole example costs too much.
        if len(c.unit.indices) == 1 or all(
            page.source.page[j].kind == "prose" for j in c.unit.indices
        ):
            continue
        for j in c.unit.indices:
            block = page.source.page[j]
            hit = page.evidence.hits[j]
            # A bare introduction ("For example, given this file:") needs its example.
            if not hit.terms or (
                block.kind == "prose" and block.text.endswith(":") and "`" not in block.text
            ):
                continue
            terms = tuple(sorted(hit.terms))
            weight = sum(page.evidence.weights[t] for t in terms)
            yield Candidate(Unit((j,)), c.section, terms, weight, weight * hit.quality, block.start)


def _passages(page: Page, ranked: Sequence[Candidate]) -> list[Offer]:
    if page.source.focused:
        matches = frozenset().union(*page.evidence.body)
        terms = tuple(sorted(matches | page.subject if page.source.section_quote else matches))
        if not terms:
            return []
        # The shared selector has already compared the rows with competing page passages.
        # Quote the result as a unit, including any facts earned by the requested fields.
        score = _coverage(terms, page.weights) * 1.8
        unit = Unit(tuple(range(len(page.source.page))))
        offer = page.offer(unit, terms, page.prior * score)
        if page.source.section_quote:
            offer = replace(offer, hits=(offer.hits[0] | page.subject, *offer.hits[1:]))
        return [offer]
    choices = []
    q = page.question
    table_query = TableQuestion.parse(q.asked)
    quote = _shingles(page.source.snippet) - _shingles(q.asked)
    ranked = list_introductions(page.source.page, ranked, page.evidence)
    for c in _examples(page, ranked):
        blocks = [page.source.page[k] for k in c.unit.indices]
        text = " ".join(b.text for b in blocks)
        value = _coverage(c.terms, page.weights)
        # Title supplies context without charging each block for restating the subject.
        context = _coverage(sorted(page.subject.difference(c.terms)), page.weights)
        score = (value + 0.35 * context + 0.38 * c.score) * answer_signal(
            q.asked, q.date, text, q.place
        )
        score *= 1 + min(0.35, len(quote & _shingles(text)) / 15)
        score *= 1 + 0.6 * math.exp(-c.start / 1800)
        # Prose about a platform is weaker evidence for "--platform" than its literal use.
        if q.flags and q.flags & flags(_LINK.sub(r"\1", text)):
            score *= 2
        if len(blocks) == 1 and blocks[0].kind == "table":
            score *= 1.35  # A labeled row often contains the fact in full.
            score *= row_priority(blocks[0], table_query)
        if q.release:
            if re.search(r"<(?:img|svg|a)\b", text, re.I):
                score *= 0.1
            elif VERSION.search(text) and _CURRENT.search(text):
                score *= 1.4
        choices.append(page.offer(c.unit, c.terms, page.prior * score))
    return choices


def _quoted(page: Page, terms: tuple[str, ...], score: float) -> Offer | None:
    # An engine may quote the subject in one sentence and the answer in the next.
    # Recover the actual page blocks, including their authored order and attribution.
    source, ev = page.source, page.evidence
    quote = _shingles(source.snippet) - _shingles(page.question.asked)
    if not quote or not source.page:
        return None
    votes = [len(quote & _shingles(b.text)) for b in source.page]
    ix = max(range(len(votes)), key=votes.__getitem__)
    if votes[ix] < 3:
        return None
    b = source.page[ix]
    near = [
        j
        for j in (ix - 1, ix + 1)
        if 0 <= j < len(votes)
        and votes[j] >= 2
        and b.path == source.page[j].path
        and b.kind == source.page[j].kind == "prose"
    ]
    indices = tuple(sorted([ix, *near]))
    if not any(ev.body[j] for j in indices):
        return None
    support = min(1.0, sum(votes[j] for j in indices) / min(20, len(quote)))
    matched = tuple(sorted(set(terms).union(*(ev.body[j] for j in indices))))
    return page.offer(Unit(indices, ((ix,),)), matched, score * (1 + support))


def _listing(page: Page, snippet: Ranking, title: Ranking) -> list[Offer]:
    candidates = snippet[0] or (title[0] if not page.source.read else [])
    if not candidates or not page.source.snippet:
        return []
    c = candidates[0]
    q = page.question
    value = _coverage(c.terms, page.weights)
    value += 0.75 * _coverage(sorted(page.subject.difference(c.terms)), page.weights)
    score = (value + 0.38 * c.score) * (1 + 1.1 / (1 + page.number)) * page.standing
    score *= answer_signal(q.asked, q.date, page.source.snippet, q.place)
    # An unread release listing can be newer than the readable release history.
    if q.release and VERSION.search(page.source.snippet) and _CURRENT.search(page.source.snippet):
        score *= 2
    # Never replace the opening of an identified answer with an isolated matching sentence.
    quoted = None if page.source.section_quote else _quoted(page, c.terms, score)
    snippet_score = score * (0.75 if any(page.evidence.body) else 1.0)
    listing = Offer(
        c.unit,
        0,
        c.terms,
        sum(page.weights[t] for t in c.terms),
        snippet_score,
        0,
        page.number,
        True,
        snippet[1].body,
    )
    return [quoted, listing] if quoted else [listing]


_LOOKUP_SNIPPET = re.compile(
    r"\b(?:watch (?:short )?(?:videos|reels) about|search for crossword clues|"
    r"find and lookup the definition, synonyms, and antonyms)\b",
    re.I,
)


def lookup_pages(items: Sequence[Source], question: str) -> frozenset[int]:
    # Topic feeds and clue indexes can echo the entire question and crowd out subject pages.
    if re.search(
        r"\b(?:crosswords?|clues?|reels?|short videos?|dictionary|synonyms?|antonyms?)\b",
        question,
        re.I,
    ):
        return frozenset()
    found = frozenset(i for i, item in enumerate(items) if _LOOKUP_SNIPPET.search(item.snippet))
    return found if sum(i < 5 for i in found) >= 2 else frozenset()


def lookup_snippets(
    ranked: Sequence[Offer], items: Sequence[Source], indexes: frozenset[int]
) -> tuple[int, ...]:
    if not indexes:
        return ()
    # Unread subject pages provide destinations even when the lookup indexes fill every read slot.
    return tuple(
        c.source
        for c in ranked
        if c.snippet and c.source not in indexes and not items[c.source].read
    )[:2]


def _priority(
    c: Offer,
    source: Source,
    count: int,
    lookup_pages: frozenset[int],
    figure: Figure | None,
    amount: Amount | None,
    question: str,
) -> Offer | None:
    # A short row or lead can deliver as much evidence as a long introductory paragraph.
    size = (
        len(source.snippet) if c.snippet else sum(len(source.page[j].text) for j in c.unit.indices)
    )
    cost = 0.6 + 0.4 * (size / 200) ** 0.7
    section = (c.section * count + c.source) * 2 + int(c.snippet)
    score = c.score**0.91 / cost
    values: tuple[FigureValue, ...] = ()
    if figure or amount:
        text = (
            source.snippet
            if c.snippet
            else assemble(tuple(source.page[j] for j in c.unit.indices))[0]
        )
        lacking = bool(amount) and not has_amount(amount, text, question)  # type: ignore[arg-type]
        # The body's own page, offered without the amount when none of its pages states one
        # (evidence_sources), stays an offer, but not an answer.
        if lacking and not (source.own and not c.snippet):
            return None
        if figure:
            if not figure.in_scope(text):
                return None
            values = figure.values(text, source.snippet_date if c.snippet else source.page_date)
    else:
        lacking = False
    structured = source.focused and not c.snippet
    answer = bool(values) or structured or (amount is not None and not lacking)
    # A recognized figure outranks a mention of its label. For other questions require
    # actual passage overlap before giving the publisher precedence.
    primary = (
        source.primary
        and not source.partial_record
        and not c.snippet
        and (
            answer
            or (figure is None and len(c.terms) >= 2 and any(c.hits[j] for j in c.unit.indices))
        )
    )
    if values:
        score *= 2
    if c.source in lookup_pages:
        score *= 0.15
    return replace(c, score=score, section=section, figures=values, answer=answer, primary=primary)


def offers(
    items: Sequence[Source],
    question: str,
    limit: int,
    indexes: frozenset[int] = frozenset(),
    *,
    amounts: bool = True,
) -> tuple[list[Offer], dict[str, float]]:
    figure = figure_target(question)
    amount = amount_request(question) if amounts else None
    # Holding weights can be identified by a column label even if the question says "holdings".
    q = parse(
        figure.row_query() + " holding weight" if figure and figure.kind == "holdings" else question
    )
    fields = [field for s in items for field in (s.page, _field(s.snippet), _field(s.title))]
    ranked = rank_collection(fields, q.query, limit, normalize=q.normalize)
    weights = _weights(ranked)
    # A version question is about one package; its lookalikes answer a different one.
    standing = standings([s.url for s in items], question) if q.release else (1.0,) * len(items)
    choices: list[Offer] = []
    for i, (body, snippet, title) in enumerate(batched(ranked, 3)):
        subject = title[1].body[0] if title[1].body else frozenset()
        page = Page(i, items[i], body[1], subject, q, weights, standing[i])
        openings = [] if items[i].focused else _openings(page)
        ranked_body = body_matches(items[i].page, body[0], body[1], question)
        candidates = _passages(page, ranked_body) + openings + _listing(page, snippet, title)
        picks = [
            pick
            for c in candidates
            if (pick := _priority(c, items[i], len(items), indexes, figure, amount, question))
            is not None
        ]
        if items[i].read and not items[i].focused:
            # A section headed by the question's word outranks a label (evidence_headed.py).
            picks = headed_first(items[i].page, picks, question, limit, weights, len(items))
        choices.extend(picks)
    # In a tight reply a recognized government answer needs a reserved passage too
    # (the VAT threshold), after any matching passage from the explicitly named body.
    if not any(c.primary for c in choices):
        choices = [
            replace(c, primary=True)
            if items[c.source].government and not c.snippet and c.answer
            else c
            for c in choices
        ]
    return sorted(choices, key=lambda c: -c.score), weights


type FigureConflicts = dict[str, dict[str, tuple[Offer, FigureValue]]]


def figure_conflicts(ranked: Sequence[Offer], items: Sequence[Source]) -> FigureConflicts:
    """For each field, keep the strongest observation of each value across publishers."""
    groups: FigureConflicts = defaultdict(dict)
    works: dict[str, set[int]] = defaultdict(set)
    hosts: dict[str, set[str]] = defaultdict(set)
    seen: set[tuple[int, str, str]] = set()
    order = sorted(ranked, key=lambda c: (c.snippet, not c.primary, -c.score))
    for offer in order:
        for value in offer.figures:
            key = (offer.source, value.field, value.when)
            if key in seen:
                continue
            seen.add(key)
            work = items[offer.source].work
            works[value.field].add(offer.source if work is None else work)
            # A page's figure belongs to the page that supplied it; a snippet to its listing.
            source = items[offer.source]
            hosts[value.field].add(
                publisher(page_key(source.url if offer.snippet else source.supplier)[0])
            )
            groups[value.field].setdefault(value.value, (offer, value))
    return {
        name: variants
        for name, variants in groups.items()
        if len(variants) > 1 and len(hosts[name]) > 1 and len(works[name]) > 1
    }
