"""A `search` reply: the passages worth their room, then every other result it found.

An `evidence` reply counts the sources it had no room for. A `search` also has to hand over
the addresses, so each result without a passage gets a section, under the number the receipt
uses for it. The passages are those an `evidence` reply of the same size would choose, less
what repeats (brief.py): choosing them in less room lost more facts than leaving out repeats.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace

from hearth.answers.evidence.brief import Snippets, brief
from hearth.answers.evidence.compose import (
    _attribute_note,
    _passage_room,
    _Readings,
    _readings,
    _reserved_parts,
    select_passages,
)
from hearth.answers.evidence.pack_views import View, _sections
from hearth.answers.evidence.reply_notes import _frame, _passage_advice
from hearth.answers.evidence.sources import Source, health
from hearth.models import Document, SearchResponse
from hearth.reply_memo import one_reply
from hearth.search.result_copies import LeftOut

_SKIPPED = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)
# How a page was read, at the end of a header's first line, changes nothing for the reader;
# `Snippet:` already says that only a search excerpt is shown.
_ORDINARY = re.compile(r"\A(.*) · (?:snippet only|plain HTTP|rendered)$", re.M)
_WARNING_CHARS = 600


def _rest(items: Sequence[Source], shown: Mapping[int, View], body: str) -> str:
    """The results outside `shown`, by index: an address another one begins with stays."""
    snippets = Snippets(body)
    sections = []
    for i, item in enumerate(items):
        if i not in shown:
            snippet = snippets.cut(item.snippet)
            sections.append(f"{item.header}\nSnippet: {snippet}" if snippet else item.header)
    return "\n\n".join(sections)


def _note(facts: _Readings, views: Mapping[int, View]) -> str:
    words = max(0, facts.total - sum(view.page[1] for view in views.values()))
    omitted = f"\n{words:,} page words omitted" if words else ""
    return facts.read + omitted + health(facts.response, _WARNING_CHARS)


@one_reply()
def render_listed(
    response: SearchResponse,
    documents: Sequence[Document],
    question: str,
    max_chars: int,
    *,
    left_out: Sequence[LeftOut] = (),
) -> str:
    """`max_chars` bounds the passages chosen; what repeats is left out and not replaced."""
    facts = _readings(response, documents, question, max_chars, len(documents), False, left_out)
    room = _passage_room(facts)
    if isinstance(room, str):
        return room
    parts = _reserved_parts(facts, room)
    pack, note = _attribute_note(facts, parts, select_passages(facts, parts, parts.room))
    items = [
        replace(item, header=_ORDINARY.sub(r"\1", item.header, count=1)) for item in facts.items
    ]
    views = brief(items, pack.views, question)
    page = _sections(items, views, render_rows=bool(pack.lookups), unread=facts.unread)
    records = _sections(items, parts.records) if parts.records else ""
    # Each gap by a sign alone; the receipt counts the words of all of them.
    body = _SKIPPED.sub(
        "[…]", "\n\n".join(filter(None, (records, note, parts.figures, parts.leads, page)))
    )
    shown = views | parts.records
    advice = _passage_advice(
        ((items[i].passage_query, view.page[0]) for i, view in shown.items()),
        facts.advice,
        read=any(doc.ok for doc in facts.docs),
    )
    text = "\n\n".join(filter(None, (body, _rest(items, shown, body))))
    return _frame(text, advice, _note(facts, shown))
