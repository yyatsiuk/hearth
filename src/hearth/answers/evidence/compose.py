"""Pack question-relevant passages and search snippets under one whole-reply limit."""

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property

from hearth.answers.evidence.bodies import fresher
from hearth.answers.evidence.checks import drop_unmatched
from hearth.answers.evidence.query import follow_up
from hearth.answers.evidence.ranking import (
    FigureConflicts,
    Offer,
    figure_conflicts,
    lookup_pages,
    lookup_snippets,
    offers,
)
from hearth.answers.evidence.record_text import RECORD_CHARS, named_record, record_text
from hearth.answers.evidence.sources import (
    Source,
    disagreement_witnesses,
    health,
    linked_sources,
    missing_primary,
    receipt,
    sources,
    sparse_listings,
    usable,
)
from hearth.answers.evidence.values import (
    Citation,
    Target,
    amount_request,
    difference,
    has_amount,
    quoted_citations,
    target,
)
from hearth.answers.evidence.wording import script_notice_subject
from hearth.answers.passages.announced import first_item, list_quote, tail_marker
from hearth.answers.passages.blocks import Block, assemble, blocks, without_captions
from hearth.answers.passages.budget import opening
from hearth.answers.passages.history import History, previously_shown, remember
from hearth.answers.passages.literal import absent_terms, asked_terms
from hearth.answers.passages.ranking import Terms, choose, lexical_matcher
from hearth.answers.passages.scripts import missing_script_terms
from hearth.answers.passages.select import focus_or_rank, select
from hearth.engine.content import word_count
from hearth.engine.table.excerpt import excerpt as table_excerpt
from hearth.models import Document, SearchResponse
from hearth.output.reply_text import _delimiters, _line
from hearth.output.table_hints import row_hints
from hearth.search.result_copies import page_key
from hearth.tools.caller import replying, words


def _quote_text(text: str) -> str:
    # Preserve signs, operators and numbers when deciding if two sources say the same thing.
    visible = re.sub(r"\[([^\[\]]*)\]\([^()\s]*\)", r"\1", text)
    return " " + " ".join(re.findall(r"\w+|[^\w\s]", visible.casefold())) + " "


def _quotes(snippet: str) -> tuple[str, ...]:
    # Engine ellipses can join non-contiguous quotes from the same page.
    return tuple(words for s in re.split(r"…|\.{3,}", snippet) if (words := _quote_text(s)).strip())


# A paragraph that opens by pointing back states the second half of a thought. Site question
# gitlab-d3: the reply showed "As a result, when a pipeline ... detects a vulnerability" but
# not the paragraph before it, which held the cause.
_BACK_REFERENCE = re.compile(
    r"(?:[*_]{1,2})?(?:As a result|As such|Therefore|Thus|Hence|Consequently|This means|"
    r"That means|This is because|Because of this|For this reason|However|In this case|"
    r"In that case|Otherwise|In other words)\b"
)


def _with_antecedent(page: Sequence[Block], indices: tuple[int, ...]) -> tuple[int, ...] | None:
    """The unit with the paragraph before it, when its first paragraph refers back to it.

    A paragraph this source already shows is left out again by the page history.
    """
    first = min(indices)
    block = page[first]
    if not first or block.kind != "prose":
        return None
    before = page[first - 1]
    if before.kind != "prose" or not before.text or before.path != block.path:
        return None
    # An oversized sentence may put the named actor just before the selected verb.
    split_sentence = (
        block.source_word > 0
        and before.source == block.source
        and not re.search(r"""[.!?]["'\u2019\u201d)\]]*$""", before.text)
    )
    if not split_sentence and not _BACK_REFERENCE.match(block.text):
        return None
    return (first - 1, *indices)


def _new_pieces(
    page: Sequence[Block], indices: tuple[int, ...], shown: set[Block]
) -> tuple[Block, ...]:
    """Keep source positions once, including a repeated prose line in the same section."""
    lines = {(b.path, b.text) for b in shown if b.kind == "prose" and b.text}
    fresh = []
    for j in indices:
        b = page[j]
        if b in shown:
            continue
        if b.kind == "prose" and b.text:
            key = (b.path, b.text)
            if key in lines:
                continue
            lines.add(key)
        fresh.append(b)
    return tuple(fresh)


@dataclass(frozen=True)
class View:
    pieces: tuple[Block, ...] = ()
    snippet: str = ""
    also: frozenset[int] = frozenset()
    score: float = 0.0
    answer: bool = False
    primary: bool = False
    list_end: int = 0

    @cached_property
    def page(self) -> tuple[str, int]:
        text, words = assemble(self.pieces)
        return text + tail_marker(self.list_end, self.pieces), words

    @cached_property
    def plain(self) -> str:
        return _quote_text(self.page[0])

    @cached_property
    def quotes(self) -> tuple[str, ...]:
        return _quotes(self.snippet)


def _order(views: dict[int, View], items: Sequence[Source] = ()) -> list[int]:
    """Fresh pages before archived, stale or past ones; then the body's own and primary pages
    first, whatever their rank (evidence_bodies.py); then answers, then strength."""

    def behind(i: int) -> bool:
        # It follows a fresher page that shows a passage of its reading; a snippet-only
        # result is not one (evidence_bodies.fresher).
        kind = items[i].later if i < len(items) else ""
        return bool(kind) and any(
            j != i
            and j < len(items)
            and views[j].pieces
            and fresher(kind, items[j].page_date, items[j].later)
            for j in views
        )

    def first(i: int) -> bool:
        # A government page the question does not name goes first only with an answer.
        official = i < len(items) and items[i].government and views[i].answer
        return views[i].primary or official

    return sorted(
        views,
        key=lambda i: (
            behind(i),
            not first(i),
            not views[i].answer,
            -views[i].score,
            i,
        ),
    )


def _sections(
    items: Sequence[Source], views: dict[int, View], *, render_rows: bool = False, unread: str = ""
) -> str:
    """Prefer a read passage over the same snippet, regardless of which fit first."""
    sections: list[str] = []
    references: list[str] = []
    ordered = _order(views, items)
    owners = _snippet_owners(views, ordered)
    for i in ordered:
        view = views[i]
        fields = [view.page[0]] if view.pieces else []
        if fields and render_rows and items[i].lookup:
            fields[0] = row_hints(fields[0])
        notes = []
        if view.snippet:
            owner = owners[i]
            if owner is None:
                fields.append("Snippet: " + view.snippet)
            elif owner != i:
                notes.append(f"Search snippet also shown in [{owner + 1}].")
        if view.also:
            refs = ", ".join(f"[{j + 1}]" for j in sorted(view.also))
            notes.append(f"Page passage also shown in {refs}.")
        if unread and fields:
            notes.insert(0, unread)
            unread = ""
        # Put the evidence before sections that only attribute a duplicate.
        target = sections if fields else references
        header = items[i].header
        if items[i].unrequested and not fields and not notes:
            header = f"[{i + 1}] {_line(items[i].url)}"
        target.append("\n".join((header, *fields, *notes)))
    return "\n\n".join(filter(None, (*sections, unread, *references)))


def _snippet_owners(views: dict[int, View], ordered: Sequence[int]) -> dict[int, int | None]:
    snippets: dict[int, str] = {}
    owners = {}
    for i in ordered:
        view = views[i]
        if view.snippet:
            owner = owners[i] = _quote_owner(i, view, views, snippets)
            if owner is None:
                snippets[i] = _quote_text(view.snippet)
    return owners


def _quote_owner(
    i: int, view: View, views: dict[int, View], snippets: dict[int, str]
) -> int | None:
    quotes = view.quotes
    if not quotes:
        return None
    if all(q in view.plain for q in quotes):
        return i
    for j, other in views.items():
        if j != i and all(q in other.plain for q in quotes):
            return j
    return next((j for j, earlier in snippets.items() if all(q in earlier for q in quotes)), None)


class _Pack:
    def __init__(
        self, items: Sequence[Source], question: str, room: int, *, amounts: bool = True
    ) -> None:
        self.items = items
        self.question = question
        self.amount = amount_request(question) if amounts else None
        self.room = room
        self.pinned: set[int] = set()
        self.views: dict[int, View] = {}
        self.body = ""
        self.seen: History = {}
        self.best = 0.0
        self.primary_figures: set[tuple[str, str]] = set()
        self.lookups = [i for i, item in enumerate(items) if item.lookup]
        self.tables(fair_share=True)

    def _put(self, i: int, view: View) -> bool:
        proposal = self.views | {i: view}
        body = _sections(self.items, proposal)
        if len(body) > self.room:
            return False
        self.views, self.body = proposal, body
        self.best = max(v.score for v in proposal.values())
        return True

    def tables(self, *, fair_share: bool) -> None:
        if not self.lookups:
            return
        other_pages = sum(item.read and not item.lookup for item in self.items)
        for pos, i in enumerate(self.lookups):
            item = self.items[i]
            view = self.views.get(i, View())
            previous = view.page[0]
            if previous == item.lookup:
                continue
            room = self.room - len(self.body)
            if fair_share:
                room //= len(self.lookups) - pos + other_pages
            room += len(previous) if i in self.views else -len(item.header) - 3
            text = table_excerpt(item.lookup, room)
            if text and text != previous:
                block = Block(text, "table", 0, 0, word_count(text), ())
                self._put(i, replace(view, pieces=(block,)))

    def snippet(self, i: int, score: float, *, answer: bool = False) -> bool:
        view = self.views.get(i, View())
        snippet = self.items[i].snippet
        trial = replace(
            view, snippet=snippet, score=max(score, view.score), answer=view.answer or answer
        )
        if self._put(i, trial):
            return True
        # A long engine quote may be the only available evidence. Keep a readable excerpt.
        room = self.room - len(self.body) - len("\n\nSnippet: …  …")
        if i not in self.views:
            room -= len(self.items[i].header) + 1
        if room < 100 or len(snippet) <= room:
            return False
        excerpt = _line(select(snippet, self.question, room).text)
        if not excerpt or (answer and self.amount and not has_amount(self.amount, excerpt)):
            return False
        start = "" if snippet.startswith(excerpt) else "… "
        end = "" if snippet.endswith(excerpt) else " …"
        return self._put(i, replace(trial, snippet=start + excerpt + end))

    def take(self, c: Offer) -> Terms:
        # A large unshown table or URL must never set the relevance floor for other sources.
        if not c.answer and not c.primary and c.score < self.best / 8:
            return frozenset()
        i = c.source
        view = self.views.get(i, View())
        if (
            self.primary_figures
            and not c.primary
            and (c.snippet or c.figures)
            and all((v.field, v.value) in self.primary_figures for v in c.figures)
        ):
            # Once the primary figure is in the reply, spend room on new figures and context.
            return frozenset()
        if c.snippet:
            if view.pieces:
                return frozenset()
            return frozenset(c.terms) if self.snippet(i, c.score, answer=c.answer) else frozenset()
        # History lets short labels repeat on different pages. Extending this same quote
        # must still emit each source position just once.
        already = set(view.pieces)
        for indices in self._options(c, view):
            blocks = _new_pieces(self.items[i].page, indices, already)
            parts, copies = previously_shown(blocks, self.seen)
            fresh = tuple(b for j, b in enumerate(parts) if j not in copies)
            if (
                fresh
                and c.answer
                and self.amount
                and not has_amount(self.amount, assemble(fresh)[0])
            ):
                continue
            also = view.also.union(int(owner) for owner in copies.values()) - {i}
            if not fresh and also == view.also:
                if (
                    len(c.unit.indices) == 1
                    and c.hits[c.unit.indices[0]]
                    and self.items[i].page[c.unit.indices[0]] in already
                ):
                    self._keep_list(i, c.unit.indices[0], view)
                continue
            pieces = tuple(sorted((*view.pieces, *fresh), key=lambda b: b.start))
            trial = View(
                pieces,
                view.snippet if not pieces or i in self.pinned else "",
                also,
                c.score if fresh and view.snippet else max(view.score, c.score),
                view.answer or (bool(fresh) and c.answer),
                view.primary or (bool(fresh) and c.primary),
                view.list_end,
            )
            if self._put(i, trial):
                remember(self.seen, fresh, str(i))
                if fresh and len(c.unit.indices) == 1 and c.hits[c.unit.indices[0]]:
                    self._keep_list(i, c.unit.indices[0], trial)
                if fresh and c.primary:
                    self.primary_figures.update((v.field, v.value) for v in c.figures)
                return frozenset().union(*(c.hits[j] for j in indices)) if fresh else frozenset()
        return frozenset()

    def _options(self, c: Offer, view: View) -> tuple[tuple[int, ...], ...]:
        i = c.source
        if c.unit.list_continuation and self.items[i].page[c.unit.indices[0]] not in view.pieces:
            first = first_item(self.items[i].page, c.unit.indices[0])
            return (first,) if first else ()
        options = (c.unit.indices, *c.unit.alternatives)
        if self.items[i].section_quote:
            # Reconsider the opening already shown when another source leaves room unused.
            room = self.room - len(self.body)
            if i in self.views:
                room += len(view.page[0])
            else:
                room -= len(self.items[i].header) + 1 + (2 if self.body else 0)
            quote = opening(self.items[i].page, room)
            if 0 < len(quote) < len(c.unit.indices):
                options = (*options, c.unit.indices[: len(quote)])
        if extended := _with_antecedent(self.items[i].page, c.unit.indices):
            # Without room for both, the unit is tried alone as before.
            options = (extended, *options)
        return options

    def _keep_list(self, i: int, intro: int, view: View) -> None:
        room = self.room - len(self.body) + len(view.page[0])
        pieces, end = list_quote(self.items[i].page, intro, view.pieces, room, self.seen)
        if end and self._put(i, replace(view, pieces=pieces, list_end=max(view.list_end, end))):
            shown = set(view.pieces)
            remember(self.seen, tuple(b for b in pieces if b not in shown), str(i))

    def follow_up(self, ranked: Sequence[Offer]) -> None:
        # A compound question's second clause can have different vocabulary from its first.
        # Preserve two source perspectives, leaving space for the full question.
        shown: set[int] = set()
        for offer in ranked:
            if offer.source not in shown and self.take(offer):
                shown.add(offer.source)
                if len(shown) == 2:
                    break

    def reserve_primary(self, ranked: Sequence[Offer]) -> Terms:
        for offer in ranked:
            if offer.primary and (found := self.take(offer)):
                return found
        return frozenset()

    def complete(self, ranked: Sequence[Offer]) -> None:
        # The selector may credit a shared paragraph to another source. This source
        # can still supply its own relevant listing without repeating a read passage.
        for candidate in ranked:
            view = self.views.get(candidate.source)
            if candidate.snippet and view and view.also and not (view.pieces or view.snippet):
                self.snippet(candidate.source, candidate.score)
        # Keep a record's PDF address and an unrequested listing's URL available for a follow-up.
        for i, item in enumerate(self.items):
            if (item.partial_record or item.unrequested) and i not in self.views:
                self._put(i, View())

    def cited(self, attr: Target) -> list[Citation]:
        ordered = _order(self.views)
        owners = _snippet_owners(self.views, ordered)
        pages = [
            claim
            for i, view in sorted(self.views.items())
            for claim in quoted_citations(
                attr, i, self.items[i].url, view.page[0], self.items[i].title
            )
        ]
        snippets = [
            claim
            for i, owner in sorted(owners.items())
            if owner is None
            for claim in quoted_citations(
                attr, i, self.items[i].url, self.views[i].snippet, self.items[i].title, snippet=True
            )
        ]
        return pages + snippets

    def differ(self, claims: Sequence[Citation]) -> str:
        # Each source's title, date and whether it is the body's own (evidence_subjects.py).
        return difference(claims, self.question, witnesses=disagreement_witnesses(self.items))

    def missing_listings(self, attr: Target) -> tuple[int, ...]:
        # A catalog's search excerpt can give a release date even when the read timed out
        # or only its track list fit. Keep that attribution if another source differs.
        visible = self.cited(attr)
        listed = [
            c
            for i, item in enumerate(self.items)
            for c in quoted_citations(attr, i, item.url, item.snippet, item.title, snippet=True)
        ]
        if not self.differ((*visible, *listed)):
            return ()
        known = {(c.index, c.value) for c in visible}
        return tuple(dict.fromkeys(c.index for c in listed if (c.index, c.value) not in known))[:4]


def _advice(
    response: SearchResponse,
    docs: Sequence[Document],
    question: str,
    items: Sequence[Source],
    index_results: bool,
) -> str:
    scrape = words("scrape(url, query)", "hearth scrape URL --query WORDS")
    read = any(doc.ok for doc in docs)
    prefix = "Search snippets only. " if not read and any(item.snippet for item in items) else ""
    paused = any(doc.block and doc.block.kind == "rate_limited" for doc in docs)
    if any(item.unrequested for item in items):
        retry = words(
            "Use scrape(url, query) separately on unrequested addresses shown.",
            f"Unrequested URLs: {scrape}.",
        )
        return prefix + retry + (" For rate limits, wait for the reset." if paused else "")
    if paused:
        return prefix + "Use another source or come back after the rate limit resets."
    if docs and all(d.meta.get("table_lookup") == "true" for d in docs):
        return ""
    if index_results:
        return prefix + words(
            "If needed, read the snippet-only subject pages together with evidence(urls=…).",
            "Read the snippet pages: hearth evidence QUESTION --url URL (repeat --url).",
        )
    if read:
        return words(
            "Missing a fact? Use scrape(url, query) on the best source below.",
            f"Missing a fact? {scrape}.",
        )
    return prefix + (
        "If needed, try a shorter search with the publisher's wording."
        if sparse_listings(response, question)
        else words(
            "If needed, use scrape(url, query) on a promising snippet.",
            f"Follow a snippet: {scrape}.",
        )
    )


def _frame(body: str, advice: str, note: str) -> str:
    # Bind both delimiters to the exact content without using randomness or a clock.
    token = hashlib.blake2s(body.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    start, end = _delimiters("evidence", token)
    return "\n".join((advice, start, body, end, note)).lstrip("\n")


_NO_MATCH = "No passage shown contains all the question's keywords together."
_NO_PASSAGE = "No page passage is shown."
_SKIP_MARKER = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _notice_matcher(question: str) -> Callable[[str], bool]:
    if subject := script_notice_subject(question):
        asked = asked_terms(subject)

        def matches(passage: str) -> bool:
            visible = without_captions(passage)
            return not missing_script_terms(visible, subject, absent_terms(visible, asked))

        return matches
    match = lexical_matcher(question)
    terms = match(question).terms
    return lambda passage: terms <= match(passage).terms


def _passage_advice(pages: Iterable[tuple[str, str]], advice: str, *, read: bool) -> str:
    """Check only quoted reading content, with the headings shown beside each passage."""
    if not read:
        return advice
    matchers: dict[str, Callable[[str], bool]] = {}
    has_passages = False
    for question, page in pages:
        if question not in matchers:
            matchers[question] = _notice_matcher(question)
        matches = matchers[question]
        for block in blocks(_SKIP_MARKER.sub("", page), len(page)):
            # The ranker may split one displayed paragraph into 1,000-character pieces.
            # Its source here is the paragraph from the reply, never the unquoted reading.
            content = block.source if block.kind == "prose" else block.text
            passage = "\n".join((*[h.line for h in block.path], content)).strip()
            if passage:
                has_passages = True
                if matches(passage):
                    return advice
    notice = _NO_MATCH if has_passages else _NO_PASSAGE
    # The lexical observation replaces the generic follow-up; specific next steps stay.
    return (
        notice
        if advice.startswith("Missing a fact?")
        else "\n".join(filter(None, (notice, advice)))
    )


def _figure_summary(
    conflicts: FigureConflicts,
    items: Sequence[Source],
    limit: int,
) -> tuple[str, tuple[Offer, ...]]:
    observations = []
    for field, variants in conflicts.items():
        entries = []
        for offer, value in variants.values():
            source = items[offer.source]
            medium = " snippet" if offer.snippet else ""
            when = value.when or "date unavailable"
            # Name the publisher even when its full quote cannot fit beside the summary.
            host = page_key(source.url)[0].removeprefix("www.")
            # figure_conflicts lists the body's own value first; say which one it is.
            mine = ", publisher's own page" if source.primary else ""
            entries.append((f"{value.value} ({when}, {host}{medium}{mine})", offer))
        name = "" if field in {"rate", "dividend"} else f" ({field})"
        observations.append((f"Sources differ{name} — ", entries))
    if not observations:
        return "", ()
    return _fit_conflicts(observations, limit)


def _fit_conflicts(
    observations: Sequence[tuple[str, list[tuple[str, Offer]]]], limit: int
) -> tuple[str, tuple[Offer, ...]]:
    omitted = "More conflicting values omitted (reply limit)."
    full_size = sum(
        len(header) + sum(len(entry) + 2 for entry, _ in entries)
        for header, entries in observations
    )
    clipped = full_size > limit
    if clipped and len(omitted) > limit:
        return "", ()
    limit -= len(omitted) + 1 if clipped else 0
    lines = []
    witnesses: list[Offer] = []
    for header, entries in observations:
        room = limit - len(header)
        count = 0
        for entry, _ in entries:
            cost = len(entry) + 2
            if cost > room:
                break
            room -= cost
            count += 1
        if count >= 2:
            lines.append(header + ", ".join(entry for entry, _ in entries[:count]) + ".")
            witnesses.extend(offer for _, offer in entries[:count])
            limit = room
    if clipped:
        lines.append(omitted)
    return "\n".join(lines), tuple(witnesses)


def _whole(items: Sequence[Source], room: int) -> tuple[str, int] | None:
    """Every reading in full, in rank order, when they fit the reply together.

    One named page that fits was cut to a few passages: a fee schedule of 985 words came back
    as 962 characters with 600 words skipped at an 8,000-character limit, where `scrape`
    showed it whole (hard panel, 2026-11-26). For pages the caller names only: a search
    reply's selection also weighs listings against each other (lookalike packages, competing
    values, snippets, linked files), which a whole reading would drop.
    """
    if not any(item.read for item in items):
        return None
    sections = []
    reserved = 0
    for i, item in enumerate(items):
        if item.read:
            body = row_hints(item.whole) if item.lookup else item.whole
            reserved += max(0, len(item.whole) - len(body))
            sections.append(f"{item.header}\n{body}")
        elif item.snippet:
            sections.append(f"{item.header}\nSnippet: {item.snippet}")
        elif item.unrequested:
            sections.append(f"[{i + 1}] {_line(item.url)}")
    body = "\n\n".join(sections)
    return (body, len(items) - len(sections)) if len(body) + reserved <= room else None


def _record_views(
    response: SearchResponse, items: Sequence[Source], room: int, question: str
) -> dict[int, View]:
    """The records the call named from the question, each whole, its first rows or the
    paragraphs the question names (evidence_records.py), sharing at most the reply's room."""
    named = [
        i
        for i, result in enumerate(response.results[: len(items)])
        if items[i].read and items[i].whole and named_record(result)
    ]
    views: dict[int, View] = {}
    for k, i in enumerate(named):
        left = room - (len(_sections(items, views)) + 2 if views else 0)
        size = min(RECORD_CHARS, left // (len(named) - k)) - len(items[i].header) - 1
        if size < 200:
            break
        text = record_text(response.results[i], items[i].whole, size, question)
        block = Block(text, "prose", 0, 0, word_count(text), ())
        views[i] = View((block,), answer=True, primary=True)
    return views


def _amount_left_nothing(items: Sequence[Source], question: str) -> bool:
    """Whether the requested amount left every page read without a passage to offer.

    A question naming a fee or a price keeps only blocks that state one. When no page read
    states one, the reply showed none of them: "latest PCE price index year over year"
    read five pages that give percentages and showed only a listing quoting "$20"
    (2026-11-26). The reply is then chosen by relevance alone.
    """
    read = [item for item in items if item.read and not item.lookup]
    return (
        amount_request(question) is not None
        and any(item.whole for item in read)
        and not any(item.page for item in read)
    )


def _focus_page(
    items: Sequence[Source],
    docs: Sequence[Document],
    question: str,
    room: int,
    limit: int,
    *,
    amounts: bool = True,
) -> View | None:
    if len(items) != 1 or not docs or not docs[0].ok or items[0].snippet or items[0].lookup:
        return None
    if items[0].section_quote:
        quote = opening(items[0].page, room - len(items[0].header) - 1)
        return View(quote) if quote else None
    # An explicitly supplied source can use the same compact selection as scrape.
    page = blocks(docs[0].markdown, limit)
    visible, _ = focus_or_rank(
        page, question, room - len(items[0].header) - 1, ranked_page=items[0].page
    )
    if (
        visible
        and amounts
        and (kind := amount_request(question))
        and not has_amount(kind, assemble(visible)[0])
    ):
        return None
    return View(visible) if visible else None


def _final_sections(
    pack: _Pack, records: dict[int, View], shown_records: str, unread: str
) -> tuple[str, str]:
    # The room for the notice was reserved once. Attach it to the first displayed section.
    if records and unread:
        shown_records = _sections(pack.items, records, unread=unread)
        unread = ""
    body = pack.body
    if pack.lookups or unread:
        body = _sections(pack.items, pack.views, render_rows=bool(pack.lookups), unread=unread)
    return shown_records, body


def _render(  # noqa: PLR0915 - whole-reply budget, source selection and formatting
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    *,
    page_limit: int = 5,
    named: bool = False,
) -> str:
    """The reply from the readings of the first `page_limit` results, `documents[i]` of
    `response.results[i]`. A capture may hold readings of all ten results; an evidence
    call's spares can read past the fifth, and the client then raises the limit to them.
    `named`: the caller named the pages; those that fit together are shown whole."""
    # A record the call named that is not what was asked is never a source (evidence_checks).
    response, documents = drop_unmatched(response, documents)
    docs = usable(documents[: min(page_limit, len(response.results))], named=named)
    # Short prose units leave room for corroboration even at the smallest supported limit.
    limit = min(420, max(180, max_chars // 7))
    items = sources(response, docs, limit, max_chars=max_chars, question=question)
    amounts = not _amount_left_nothing(items, question)
    if not amounts:
        items = sources(
            response, docs, limit, max_chars=max_chars, question=question, amounts=False
        )
    total = sum(s.words for s in items)
    read = receipt(response, docs)
    indexes = lookup_pages(items, question)
    advice = _advice(response, docs, question, items, bool(indexes))

    unrequested = {i for i, item in enumerate(items) if item.unrequested}

    def footer(omitted: int, words: int, omitted_urls: int = 0) -> str:
        noun = "source" if named and omitted == 1 else "sources"
        text = f"{read}\n{omitted} {noun} omitted · {words:,} page words omitted"
        if omitted_urls:
            text += f" · {omitted_urls} unrequested URLs omitted"
        return text + health(response)

    empty = footer(len(items), total, len(unrequested))
    # Keep the same passage budget for both spellings of the advice.
    with replying("mcp", "evidence"):
        budget_advice = _advice(response, docs, question, items, bool(indexes))
    overhead = len(_frame("", budget_advice, empty))
    if named and len(items) == 1:
        # "0 sources omitted" takes one more character than "1 source omitted".
        overhead += 1
    unread = missing_primary(items)
    room = max_chars - overhead - (len(unread) + 1 if unread else 0)
    if room < 0:
        return "" if named else empty[: max(0, max_chars)]

    if named and not any(item.whole for item in items):
        return ""
    if named and (whole := _whole(items, room)) is not None:
        body, omitted = whole
        advice = _passage_advice(
            ((item.passage_query, item.whole) for item in items if item.read), advice, read=True
        )
        return _frame("\n".join(filter(None, (body, unread))), advice, footer(omitted, 0))

    if view := _focus_page(items, docs, question, room, limit, amounts=amounts):
        return _frame(
            _sections(items, {0: view}, unread=unread),
            _passage_advice(((items[0].passage_query, view.page[0]),), advice, read=True),
            footer(0, max(0, total - view.page[1])),
        )

    records = _record_views(response, items, room, question)
    shown_records = _sections(items, records) if records else ""
    room -= len(shown_records) + 2 if records else 0
    ranked, weights = offers(items, question, limit, indexes, amounts=amounts)
    ranked = [offer for offer in ranked if offer.source not in records]
    figures, witnesses = _figure_summary(figure_conflicts(ranked, items), items, room // 2)
    room -= len(figures) + 2 if figures else 0

    second = follow_up(question)
    leads, cited = linked_sources(docs, items, question, room // 9, compound=bool(second))
    room -= len(leads) + 2 if leads else 0
    followups = (
        [
            o
            for o in offers(items, second, limit, indexes, amounts=amounts)[0]
            if o.source not in records
        ]
        if second
        else []
    )

    def select_passages(room: int, pinned: tuple[int, ...] = ()) -> _Pack:
        pack = _Pack(items, question, room, amounts=amounts)
        for i in (*pinned, *lookup_snippets(ranked, items, indexes)):
            if pack.snippet(i, 0.0):
                pack.pinned.add(i)
        if second:
            pack.room = room // 2
            for i in cited:
                if pack.snippet(i, 0.0):
                    pack.pinned.add(i)
            pack.follow_up(followups)
            pack.room = room
        answered = pack.reserve_primary(ranked)
        for witness in witnesses:
            if witness.snippet:
                if pack.snippet(witness.source, witness.score, answer=True):
                    pack.pinned.add(witness.source)
            else:
                pack.take(witness)
        # A matched section's fair share goes to its opening before question echoes spend it.
        sections = [o for o in ranked if items[o.source].section_quote and not o.snippet]
        share = room // max(1, sum(s.read for s in items))
        for offer in sections:
            pack.room = min(room, len(pack.body) + share)
            answered |= pack.take(offer)
        pack.room = room
        choose(ranked, weights, pack.take, novelty=0.45, answered=answered)
        pack.complete(ranked)
        # A source without a passage leaves room to show more complete rows.
        pack.tables(fair_share=False)
        for offer in sections:
            pack.take(offer)
        return pack

    pack = select_passages(room)
    note = ""
    if attr := target(question):
        original = pack
        pinned = pack.missing_listings(attr)
        if pinned:
            pack = select_passages(room, pinned)
        note = pack.differ(pack.cited(attr))
        if note and len(pack.body) + len(note) + 2 > room:
            smaller = select_passages(room - len(note) - 2, pinned)
            shorter_note = smaller.differ(smaller.cited(attr))
            if shorter_note and len(smaller.body) + len(shorter_note) + 2 <= room:
                pack, note = smaller, shorter_note
            else:
                note = ""
        if not note:
            pack = original
    views = pack.views | records
    shown = sum(v.page[1] for v in views.values())
    if named and not (shown or shown_records):
        return ""
    shown_records, body = _final_sections(pack, records, shown_records, unread)
    return _frame(
        "\n\n".join(filter(None, (shown_records, note, figures, leads, body))),
        _passage_advice(
            ((items[i].passage_query, view.page[0]) for i, view in views.items()),
            advice,
            read=any(d.ok for d in docs),
        ),
        footer(len(items) - len(views), total - shown, len(unrequested - views.keys())),
    )


def render(
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    *,
    page_limit: int = 5,
    named: bool = False,
) -> str:
    def pack(limit: int) -> str:
        return _render(response, documents, question, limit, page_limit=page_limit, named=named)

    reply = pack(max_chars)
    # The usual notice replaces the budgeted generic advice. Only recut the passages if
    # a specific instruction (e.g. a rate-limit reset) and the new notice don't both fit.
    if len(reply) > max_chars and reply.startswith((_NO_MATCH, _NO_PASSAGE)):
        return pack(max_chars - len(_NO_MATCH) - 1)
    return reply
