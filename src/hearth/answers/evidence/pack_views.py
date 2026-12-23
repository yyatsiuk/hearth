"""One source's view of what it shows, and the views rendered into reply sections."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from hearth.answers.evidence.bodies import fresher
from hearth.answers.evidence.sources import Source
from hearth.answers.passages.announced import tail_marker
from hearth.answers.passages.blocks import Block, assemble
from hearth.output.reply_text import _line
from hearth.output.table_hints import row_hints


def _quote_text(text: str) -> str:
    # Preserve signs, operators and numbers when deciding if two sources say the same thing.
    visible = re.sub(r"\[([^\[\]]*)\]\([^()\s]*\)", r"\1", text)
    return " " + " ".join(re.findall(r"\w+|[^\w\s]", visible.casefold())) + " "


def _quotes(snippet: str) -> tuple[str, ...]:
    # Engine ellipses can join non-contiguous quotes from the same page.
    return tuple(words for s in re.split(r"…|\.{3,}", snippet) if (words := _quote_text(s)).strip())


# Opens the page's own line shown for a value of its search excerpt (excerpt_values.py).
KEPT_LABEL = "Also on this page: "


@dataclass(frozen=True)
class View:
    pieces: tuple[Block, ...] = ()
    snippet: str = ""
    also: frozenset[int] = frozenset()
    score: float = 0.0
    answer: bool = False
    primary: bool = False
    list_end: int = 0
    kept: str = ""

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
        # Ranked and cut as stored, shown shorter: the packer measures what is shown.
        fields = [items[i].shown(view.page[0])] if view.pieces else []
        if fields and render_rows and items[i].lookup:
            fields[0] = row_hints(fields[0])
        if view.kept:
            fields.append(KEPT_LABEL + view.kept)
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
