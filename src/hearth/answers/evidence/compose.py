"""Pack question-relevant passages and search snippets under one whole-reply limit."""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from hearth.answers.evidence.checks import drop_unmatched
from hearth.answers.evidence.excerpt_values import keep_excerpt_values
from hearth.answers.evidence.pack import _Pack
from hearth.answers.evidence.pack_views import View, _sections
from hearth.answers.evidence.query import follow_up
from hearth.answers.evidence.ranking import (
    Offer,
    figure_conflicts,
    lookup_pages,
    lookup_snippets,
    offers,
)
from hearth.answers.evidence.record_text import RECORD_CHARS, named_record, record_text
from hearth.answers.evidence.reply_notes import (
    _NO_MATCH,
    _NO_PASSAGE,
    _advice,
    _figure_summary,
    _frame,
    _passage_advice,
)
from hearth.answers.evidence.sources import (
    Source,
    health,
    linked_sources,
    missing_primary,
    receipt,
    sources,
    usable,
)
from hearth.answers.evidence.values import amount_request, has_amount, target
from hearth.answers.passages.blocks import Block, assemble, blocks
from hearth.answers.passages.budget import opening
from hearth.answers.passages.ranking import choose
from hearth.answers.passages.select import focus_or_rank
from hearth.engine.content import word_count
from hearth.models import Document, SearchResponse, SearchResult
from hearth.output.reply_text import _line
from hearth.output.table_hints import row_hints
from hearth.reply_memo import one_reply
from hearth.search.result_copies import LeftOut
from hearth.tools.caller import replying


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
        and not has_amount(kind, assemble(visible)[0], question)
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


@dataclass(frozen=True)
class _Readings:
    response: SearchResponse
    docs: Sequence[Document]
    question: str
    max_chars: int
    named: bool
    limit: int
    items: Sequence[Source]
    amounts: bool
    total: int
    read: str
    indexes: frozenset[int]
    advice: str
    unrequested: set[int]

    @cached_property
    def unread(self) -> str:
        return missing_primary(self.items)

    def footer(self, omitted: int, words: int, omitted_urls: int = 0) -> str:
        noun = "source" if self.named and omitted == 1 else "sources"
        text = f"{self.read}\n{omitted} {noun} omitted · {words:,} page words omitted"
        if omitted_urls:
            text += f" · {omitted_urls} unrequested URLs omitted"
        return text + health(self.response)


def _readings(
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    page_limit: int,
    named: bool,
    left_out: Sequence[LeftOut] = (),
) -> _Readings:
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
    read = receipt(response, docs, left_out)
    indexes = lookup_pages(items, question)
    advice = _advice(response, docs, question, items, bool(indexes))

    unrequested = {i for i, item in enumerate(items) if item.unrequested}
    return _Readings(
        response=response,
        docs=docs,
        question=question,
        max_chars=max_chars,
        named=named,
        limit=limit,
        items=items,
        amounts=amounts,
        total=total,
        read=read,
        indexes=indexes,
        advice=advice,
        unrequested=unrequested,
    )


def _passage_room(facts: _Readings) -> int | str:
    """Return the passage budget or the finished reply when nothing can be shown."""
    empty = facts.footer(len(facts.items), facts.total, len(facts.unrequested))
    # Keep the same passage budget for both spellings of the advice.
    with replying("mcp", "evidence"):
        budget_advice = _advice(
            facts.response, facts.docs, facts.question, facts.items, bool(facts.indexes)
        )
    overhead = len(_frame("", budget_advice, empty))
    if facts.named and len(facts.items) == 1:
        # "0 sources omitted" takes one more character than "1 source omitted".
        overhead += 1
    unread = facts.unread
    room = facts.max_chars - overhead - (len(unread) + 1 if unread else 0)
    if room < 0:
        return "" if facts.named else empty[: max(0, facts.max_chars)]

    if facts.named and not any(item.whole for item in facts.items):
        return ""
    return room


def _named_pages(facts: _Readings, room: int) -> str | None:
    if facts.named and (whole := _whole(facts.items, room)) is not None:
        body, omitted = whole
        advice = _passage_advice(
            ((item.passage_query, item.whole) for item in facts.items if item.read),
            facts.advice,
            read=True,
        )
        return _frame(
            "\n".join(filter(None, (body, facts.unread))), advice, facts.footer(omitted, 0)
        )
    return None


def _focused_reply(facts: _Readings, room: int) -> str | None:
    if view := _focus_page(
        facts.items, facts.docs, facts.question, room, facts.limit, amounts=facts.amounts
    ):
        return _frame(
            _sections(facts.items, {0: view}, unread=facts.unread),
            _passage_advice(
                ((facts.items[0].passage_query, view.page[0]),), facts.advice, read=True
            ),
            facts.footer(0, max(0, facts.total - view.page[1])),
        )
    return None


@dataclass(frozen=True, slots=True)
class _Reserved:
    records: dict[int, View]
    shown_records: str
    ranked: list[Offer]
    weights: dict[str, float]
    figures: str
    witnesses: tuple[Offer, ...]
    second: str
    leads: str
    cited: tuple[int, ...]
    followups: list[Offer]
    room: int


def _reserved_parts(facts: _Readings, room: int) -> _Reserved:
    items, question, limit, indexes = facts.items, facts.question, facts.limit, facts.indexes
    records = _record_views(facts.response, items, room, question)
    shown_records = _sections(items, records) if records else ""
    room -= len(shown_records) + 2 if records else 0
    ranked, weights = offers(items, question, limit, indexes, amounts=facts.amounts)
    ranked = [offer for offer in ranked if offer.source not in records]
    figures, witnesses = _figure_summary(figure_conflicts(ranked, items), items, room // 2)
    room -= len(figures) + 2 if figures else 0

    second = follow_up(question)
    leads, cited = linked_sources(facts.docs, items, question, room // 9, compound=bool(second))
    room -= len(leads) + 2 if leads else 0
    followups = (
        [
            o
            for o in offers(items, second, limit, indexes, amounts=facts.amounts)[0]
            if o.source not in records
        ]
        if second
        else []
    )
    return _Reserved(
        records=records,
        shown_records=shown_records,
        ranked=ranked,
        weights=weights,
        figures=figures,
        witnesses=witnesses,
        second=second,
        leads=leads,
        cited=cited,
        followups=followups,
        room=room,
    )


def select_passages(
    facts: _Readings, parts: _Reserved, room: int, pinned: tuple[int, ...] = ()
) -> _Pack:
    pack = _Pack(facts.items, facts.question, room, amounts=facts.amounts)
    for i in (*pinned, *lookup_snippets(parts.ranked, facts.items, facts.indexes)):
        if pack.snippet(i, 0.0):
            pack.pinned.add(i)
    if parts.second:
        pack.room = room // 2
        for i in parts.cited:
            if pack.snippet(i, 0.0):
                pack.pinned.add(i)
        pack.follow_up(parts.followups)
        pack.room = room
    answered = pack.reserve_primary(parts.ranked)
    for witness in parts.witnesses:
        if witness.snippet:
            if pack.snippet(witness.source, witness.score, answer=True):
                pack.pinned.add(witness.source)
        else:
            pack.take(witness)
    # A matched section's fair share goes to its opening before question echoes spend it.
    sections = [o for o in parts.ranked if facts.items[o.source].section_quote and not o.snippet]
    share = room // max(1, sum(s.read for s in facts.items))
    for offer in sections:
        pack.room = min(room, len(pack.body) + share)
        answered |= pack.take(offer)
    pack.room = room
    choose(parts.ranked, parts.weights, pack.take, novelty=0.45, answered=answered)
    pack.complete(parts.ranked)
    # A source without a passage leaves room to show more complete rows.
    pack.tables(fair_share=False)
    for offer in sections:
        pack.take(offer)
    return keep_excerpt_values(pack)


def _attribute_note(facts: _Readings, parts: _Reserved, pack: _Pack) -> tuple[_Pack, str]:
    room = parts.room
    note = ""
    if attr := target(facts.question):
        original = pack
        pinned = pack.missing_listings(attr)
        if pinned:
            pack = select_passages(facts, parts, room, pinned)
        note = pack.differ(pack.cited(attr))
        if note and len(pack.body) + len(note) + 2 > room:
            smaller = select_passages(facts, parts, room - len(note) - 2, pinned)
            shorter_note = smaller.differ(smaller.cited(attr))
            if shorter_note and len(smaller.body) + len(shorter_note) + 2 <= room:
                pack, note = smaller, shorter_note
            else:
                note = ""
        if not note:
            pack = original
    return pack, note


def _render(
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    *,
    page_limit: int = 5,
    named: bool = False,
    left_out: Sequence[LeftOut] = (),
) -> str:
    """The reply from the readings of the first `page_limit` results, `documents[i]` of
    `response.results[i]`. A capture may hold readings of all ten results; an evidence
    call's spares can read past the fifth, and the client then raises the limit to them.
    `named`: the caller named the pages; those that fit together are shown whole.
    `left_out`: addresses not read because they copy a result shown; the receipt names them."""
    facts = _readings(response, documents, question, max_chars, page_limit, named, left_out)
    room = _passage_room(facts)
    if isinstance(room, str):
        return room
    if (reply := _named_pages(facts, room)) is not None:
        return reply
    if (reply := _focused_reply(facts, room)) is not None:
        return reply
    parts = _reserved_parts(facts, room)
    pack = select_passages(facts, parts, parts.room)
    pack, note = _attribute_note(facts, parts, pack)
    views = pack.views | parts.records
    shown = sum(v.page[1] for v in views.values())
    if named and not (shown or parts.shown_records):
        return ""
    shown_records, body = _final_sections(pack, parts.records, parts.shown_records, facts.unread)
    return _frame(
        "\n\n".join(filter(None, (shown_records, note, parts.figures, parts.leads, body))),
        _passage_advice(
            ((facts.items[i].passage_query, view.page[0]) for i, view in views.items()),
            facts.advice,
            read=any(d.ok for d in facts.docs),
        ),
        facts.footer(
            len(facts.items) - len(views),
            facts.total - shown,
            len(facts.unrequested - views.keys()),
        ),
    )


def begin_picking(document: Document, question: str, max_chars: int) -> None:
    """Take one page apart before the others are in: inside `one_reply`, `render` finds what
    depends on this page and the question alone already done.

    Only the step the reply reuses: over 36 questions of four stored pages it moved 62 of the
    reply's 134 ms out of the wait for 29 ms more work; a whole reply from each page moved 87
    for 102 (2026-12-22).
    """
    result = SearchResult(title=document.title or document.url, url=document.url)
    response = SearchResponse(query=question, results=(result,))
    _readings(response, (document,), question, max_chars, 1, False, ())


@one_reply()
def render(
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    *,
    page_limit: int = 5,
    named: bool = False,
    left_out: Sequence[LeftOut] = (),
) -> str:
    def pack(limit: int) -> str:
        return _render(
            response,
            documents,
            question,
            limit,
            page_limit=page_limit,
            named=named,
            left_out=left_out,
        )

    reply = pack(max_chars)
    # The usual notice replaces the budgeted generic advice. Only recut the passages if
    # a specific instruction (e.g. a rate-limit reset) and the new notice don't both fit.
    if len(reply) > max_chars and reply.startswith((_NO_MATCH, _NO_PASSAGE)):
        return pack(max_chars - len(_NO_MATCH) - 1)
    return reply
