"""A `batch_search` reply: one section per query, the whole reply held to `max_chars`.

Agent programs keep only part of a long tool reply. In a session reviewed on 2026-12-26 one
program kept about 20,000 characters: 28 of 99 queries never reached the agent, because each
section could take its part of 60,000. The default now fits such a program, and a caller can
ask for more. A batch that fits prints every section whole. In one that does not, each query
gets an equal part of the room still left and what a query leaves goes to those after it, as
in `output/batch.py`. A shortened section keeps its heading, engine health, its first results
with whole addresses and the first page passage, then whatever else fits, and names the rest.
Results that do not show a quoted search's words (`quoted_order.py`) get the room the others leave.
"""

from collections.abc import Sequence
from dataclasses import replace

from hearth.answers.passages.history import History
from hearth.config import KEENABLE_ENGINE
from hearth.models import Document, SearchResponse, SearchResult
from hearth.output.batch import _share
from hearth.output.document import aggregate_document
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.reply_memo import one_reply
from hearth.search.output import (
    _coverage_warning,
    _failure,
    _header,
    _health_line,
    _listing,
    _render,
    format_warning,
)
from hearth.search.parsing import phrase_warning
from hearth.search.previews import LONG_CHARS, LONG_RESULTS, cut
from hearth.search.quoted_order import Arranged, arrange, brief_parts
from hearth.search.snippet_parts import PASSAGE_CHARS, SnippetParts, joined, split
from hearth.temporal import requested_period
from hearth.tools.caller import arg, notice_budget, words

# Pi keeps about 20,000 characters of a reply and Claude Code 10,000 tokens in the setup
# measured on 2026-12-26; the rest is room for what a client adds around the reply.
DEFAULT_CHARS = 18_000
# Below this, ten queries have no room for a result each.
MIN_CHARS = 10_000
MAX_CHARS = 60_000

_TITLE = 160
_BRIEF_QUOTE = 240
_WHOLE_QUOTE = 600
# A passage or page text shorter than this says too little for its place.
_MIN_PASSAGE = 200
_MIN_PAGE = 300
# The results listed before any second passage, and before a page's text when no result
# has a passage.
_FIRST = 5
_BEFORE_PAGE = 3
_LEFT_OUT_CHARS = 160
# A data file's rows are chosen by its own reader, not by sentence.
_PROSE = frozenset({"html", "pdf", "adapter", "video"})


@one_reply()
def render_batch_search(
    responses: Sequence[SearchResponse],
    max_chars_each: int = 6000,
    max_chars: int = DEFAULT_CHARS,
) -> str:
    """Every query's heading, health and best results, in at most `max_chars` characters."""
    if responses and all(
        r.failed
        and not r.disabled_engines
        and r.error == responses[0].error
        and not phrase_warning(r.query, ())
        for r in responses
    ):
        return f"Status: ERROR\n{responses[0].error}"
    seen: History = {}
    whole = [_render(r, max_chars_each, seen, bounded=True) for r in responses]
    sizes = [len(section) for section in whole]
    if sum(sizes) + 2 * (len(sizes) - 1) <= max_chars:
        return "\n\n".join(whole)
    total = len(responses)
    left = max_chars - len(_note(total, total, max_chars)) - 2 * total
    seen = {}
    sections: list[str] = []
    shortened = 0
    for index, response in enumerate(responses):
        share = _share(sizes[index:], left)
        # Passages shown are remembered only once the section that shows them is kept.
        history = seen.copy()
        section = _render(response, max_chars_each, history, bounded=True)
        if len(section) <= share:
            seen.update(history)
        else:
            section = _shortened(response, max_chars_each, seen, share)
            shortened += 1
        sections.append(section)
        left -= len(section)
    if not shortened:
        return "\n\n".join(sections)
    return "\n\n".join((_note(shortened, total, max_chars), *sections))


def _note(shortened: int, total: int, max_chars: int) -> str:
    more = f" or pass {arg('max_chars')} (up to {MAX_CHARS:,})" if max_chars < MAX_CHARS else ""
    alone = words("call search with that query alone", "run hearth search with that query alone")
    return (
        f"Shortened to fit {max_chars:,} characters: {shortened} of {total} queries. "
        f"For what a query left out, {alone} and the same options{more}."
    )


def _shortened(response: SearchResponse, limit: int, seen: History, share: int) -> str:
    if response.failed:
        return _bounded(_failure(response), share)
    arranged = arrange(response)
    response = arranged.response
    header = _short_header(response, share // 4)
    opening, closing = _delimiters("search results")
    health = _bounded(_health_line(response, brief=True), share // 4)
    fixed = len(header) + len(opening) + len(closing) + len(health) + _LEFT_OUT_CHARS + 5
    packed = _Packed(arranged, limit, seen, share - fixed - len(arranged.line) - 1)
    packed.fill()
    left_out = _bounded(packed.left_out(), _LEFT_OUT_CHARS)
    lines = (header, opening, *packed.lines(), closing, left_out, health)
    return "\n".join(line for line in lines if line)


def _short_header(response: SearchResponse, limit: int) -> str:
    header = _header(response, True)
    if len(header) <= limit:
        return header
    empty = "" if response.results else "\nZero results."
    warnings = (_coverage_warning(response), *map(format_warning, response.warnings))
    half = limit // 2
    notes = _bounded(" ".join(filter(None, warnings)), half - 1)
    query = _bounded("Search: " + _line(response.query), limit - half - len(empty))
    return (notes + "\n" if notes else "") + query + empty


class _Packed:
    """The results of one query that fit its share, the most useful parts first."""

    def __init__(self, arranged: Arranged, limit: int, seen: History, room: int) -> None:
        response, self.above, self.line = arranged.response, arranged.above, arranged.line
        self.results = dict(enumerate(response.results, 1))
        self.query = response.query
        self.period = requested_period(response.query)
        self.limit, self.seen, self.room = limit, seen, room
        self.parts = {i: split(r.snippet) for i, r in self.results.items()}
        # Passages taken from the text of a page read in full, whose reply has a frame of
        # some 400 characters: without deep search a small share has room for these alone.
        self.taken: set[int] = set()
        for i, result in self.results.items():
            if i > self.above:
                self.parts[i] = brief_parts(self.parts[i])
            elif not self.parts[i].passage and (passage := _page_passage(result, self.query)):
                self.parts[i] = replace(self.parts[i], passage=passage)
                self.taken.add(i)
        self.quotes: dict[int, int] = {}
        self.passages: dict[int, str] = {}
        self.listings: dict[int, str] = {}
        self.pages: dict[int, str] = {}

    def fill(self) -> None:
        ranks = list(self.results)
        upper = ranks[: self.above]
        # Deep search lists the pages it read first by what they say: the first passage is
        # the strongest. Its place is kept before the other results take the room.
        lead = next((i for i in upper if self.parts[i].passage), None)
        if lead:
            self._list(lead)
            self._passage(lead, self.room * 2 // 5)
        for i in upper[:_BEFORE_PAGE]:
            self._list(i)
        # Keenable's first preview is what most often saves a page read: it grows first.
        if upper and self._keenable(upper[0]):
            self._lengthen(upper[0])
        if lead is None and (page := next((i for i in upper if self._readable(i)), None)):
            self._list(page)
            self._page(page, self.room * 3 // 5)
        for i in upper[_BEFORE_PAGE:_FIRST]:
            self._list(i)
        for i in upper:
            self._passage(i, self.room)
        for i in upper[:_BEFORE_PAGE]:
            self._widen(i)
        # The results under the quoted-words line come after all of the above.
        for i in ranks[min(_FIRST, self.above) :]:
            self._list(i)
        for i in ranks:
            self._page(i, self.room)
        for i in ranks:
            self._widen(i)

    def lines(self) -> list[str]:
        first_below = min((i for i in self.listings if i > self.above), default=None)
        return [
            text
            for i in sorted(self.listings)
            for text in (self.line if i == first_below else "", self.listings[i], self.pages.get(i))
            if text
        ]

    def left_out(self) -> str:
        shown = self.listings
        missing = {
            "results": [i for i in self.results if i not in shown],
            "page text of": [
                i
                for i, r in self.results.items()
                if i in shown and r.document and not self.pages.get(i)
            ],
            "page passages of": [
                i
                for i in shown
                if self.parts[i].passage and i not in self.passages and i not in self.taken
            ],
            "parts of the quotes of": [i for i in shown if self._quote_cut(i)],
            "parts of the passages of": [
                i
                for i, passage in self.passages.items()
                if passage != self.parts[i].passage and i not in self.taken
            ],
        }
        named = [f"{what} {_ranges(sorted(ranks))}" for what, ranks in missing.items() if ranks]
        return "Left out to fit: " + "; ".join(named) + "." if named else ""

    def _keenable(self, i: int) -> bool:
        return KEENABLE_ENGINE in self.results[i].engines

    def _whole(self, i: int) -> int:
        return LONG_CHARS if self._keenable(i) and i <= LONG_RESULTS else _WHOLE_QUOTE

    def _quote_cut(self, i: int) -> bool:
        return self.quotes[i] < min(len(_line(self.parts[i].quote)), self._whole(i))

    def _lengthen(self, i: int) -> None:
        """As much of the quote as there is room for, longest first."""
        size = self._whole(i)
        while i in self.listings and self._quote_cut(i) and size > self.quotes[i]:
            if self._show(i, size, self.passages.get(i, "")):
                return
            size = size * 4 // 5

    def _readable(self, i: int) -> bool:
        document = self.results[i].document
        return document is not None and document.ok

    def _show(self, i: int, quote: int, passage: str) -> bool:
        """List result `i` with this much of its quote and this passage, if there is room."""
        result, parts = self.results[i], self.parts[i]
        shorten = cut if self._keenable(i) else _bounded
        text = shorten(_line(parts.quote), quote) if quote else ""
        snippet = joined(SnippetParts(text, passage, parts.dates, parts.window))
        title = _bounded(_line(result.title), _TITLE)
        shown: SearchResult = result.model_copy(update={"title": title, "snippet": snippet})
        listing = _listing(i, shown, self.period)
        before = len(self.listings[i]) + 1 if i in self.listings else 0
        cost = len(listing) + 1 - before
        if cost > self.room:
            return False
        self.room -= cost
        self.listings[i], self.quotes[i] = listing, quote
        if passage:
            self.passages[i] = passage
        return True

    def _list(self, i: int) -> None:
        # The address is kept whole or the result is left out: half an address opens nothing.
        if i not in self.listings and not self._show(i, _BRIEF_QUOTE, ""):
            self._show(i, 0, "")

    def _widen(self, i: int) -> None:
        if i in self.listings and self._quote_cut(i):
            self._show(i, max(_WHOLE_QUOTE, self.quotes[i]), self.passages.get(i, ""))

    def _passage(self, i: int, room: int) -> None:
        passage = self.parts[i].passage
        if not passage or i not in self.listings or i in self.passages:
            return
        size = min(PASSAGE_CHARS, room - 20)
        if len(passage) > size:
            if size < _MIN_PASSAGE:
                return
            passage = _reselected(passage, self.query, size)
        self._show(i, self.quotes[i], passage)

    def _page(self, i: int, room: int) -> None:
        document = self.results[i].document
        if document is None or i not in self.listings or i in self.pages:
            return
        taken = self.passages.get(i, "") if i in self.taken else ""
        if taken:
            # The page's text holds this passage; its room goes to the page.
            before = self.room
            del self.passages[i]
            self._show(i, self.quotes[i], "")
            room += self.room - before
        if not self._fit_page(i, document, room) and taken:
            self._show(i, self.quotes[i], taken)

    def _fit_page(self, i: int, document: Document, room: int) -> bool:
        size = min(self.limit, room)
        least = min(_MIN_PAGE, self.limit)
        while size >= least:
            # Sized with the longer of the two callers' notices, so both keep the same text.
            with notice_budget():
                cost = len(aggregate_document(document, size, self.query, self.seen.copy()))
            history = self.seen.copy()
            page = aggregate_document(document, size, self.query, history)
            cost = max(cost, len(page)) + 1
            if cost <= room:
                self.pages[i] = page
                self.seen.update(history)
                self.room -= cost
                return True
            size = min(size * 3 // 4, size - (cost - room))
        return False


def _page_passage(result: SearchResult, query: str) -> str:
    document = result.document
    if (
        document is None
        or not document.ok
        or document.content_type not in _PROSE
        or document.meta.get("table_lookup") == "true"
    ):
        return ""
    from hearth.answers.passages.select import select  # noqa: PLC0415 - as in _reselected

    excerpt = select(document.markdown, query, PASSAGE_CHARS)
    text = excerpt.text.strip()
    return text if excerpt.matched and len(text) <= PASSAGE_CHARS else ""


def _reselected(passage: str, query: str, size: int) -> str:
    """The sentences of a passage that bear on the query, within `size`."""
    # Passage selection imports search.features while the CLI is loading.
    from hearth.answers.passages.select import select  # noqa: PLC0415

    mark = "… (shortened)"
    excerpt = select(passage, query, size - len(mark) - 1)
    text = excerpt.text.strip() if excerpt.matched else ""
    if not text or len(text) > size - len(mark) - 1:
        return _bounded(_line(passage), size)
    return f"{text} {mark}"


def _ranges(ranks: Sequence[int]) -> str:
    """`1, 4-6` for 1, 4, 5, 6."""
    runs: list[list[int]] = []
    for rank in ranks:
        if runs and rank == runs[-1][1] + 1:
            runs[-1][1] = rank
        else:
            runs.append([rank, rank])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)
