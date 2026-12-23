"""The stateful first-fit packer that fills the room left in an evidence reply."""

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.answers.evidence.pack_views import View, _order, _sections, _snippet_owners
from hearth.answers.evidence.ranking import Offer
from hearth.answers.evidence.sources import Source, disagreement_witnesses
from hearth.answers.evidence.values import (
    Citation,
    Target,
    amount_request,
    difference,
    has_amount,
    quoted_citations,
)
from hearth.answers.passages.announced import first_item, list_quote
from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.budget import opening
from hearth.answers.passages.history import History, previously_shown, remember
from hearth.answers.passages.ranking import Terms
from hearth.answers.passages.select import select
from hearth.engine.content import word_count
from hearth.engine.table.excerpt import excerpt as table_excerpt
from hearth.output.reply_text import _line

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

    def keep_line(self, i: int, line: str) -> bool:
        """Show the page's own line with a source's passages, when it fits (excerpt_values.py)."""
        return self._put(i, replace(self.views[i], kept=line))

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
        if not excerpt or (
            answer and self.amount and not has_amount(self.amount, excerpt, self.question)
        ):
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
                and not has_amount(self.amount, assemble(fresh)[0], self.question)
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
                room += len(self.items[i].shown(view.page[0]))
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
        room = self.room - len(self.body) + len(self.items[i].shown(view.page[0]))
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
                attr, i, self.items[i].supplier, view.page[0], self.items[i].title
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
