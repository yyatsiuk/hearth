"""Read examples and short runs as units while retaining each block's source position."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.answers.passages.facts import bindings
from hearth.answers.passages.stamps import stamped_values
from hearth.answers.passages.table_headers import NUMBERED_CAPTION
from hearth.answers.passages.table_notes import table_note_indices
from hearth.answers.passages.value_runs import value_runs
from hearth.reply_memo import per_reply

# Some extractors emit the filename and line-number gutter as paragraphs before the code.
_GUTTER = re.compile(r"(?:\d+|[\w.-]+\.\w+)")
_STATEMENT = re.compile(r"^[^\s=]+\s*=\S|[;{}]$|^`[^`]+`$")
_MAX_RUN = 1000


@dataclass(frozen=True, slots=True)
class Unit:
    indices: tuple[int, ...]
    # Shorter, independently readable pieces to try when the whole example cannot fit.
    alternatives: tuple[tuple[int, ...], ...] = ()
    # A list may bid at its introduction's score once another unit has shown that introduction.
    list_continuation: bool = False


def _line_kind(block: Block) -> str:
    if block.kind != "prose":
        return block.kind
    if is_list_item(block.text):
        return "list"
    if len(block.text) <= 150 and "\n" not in block.text:
        if _STATEMENT.search(block.text):
            return "statement"
        if 0 < block.words <= 8 and block.text[-1] not in ":?!":
            return "step" if block.text.endswith(".") else "label"
    return ""


def _run_end(page: tuple[Block, ...], i: int, kind: str, limit: int) -> int:
    end, size = i + 1, len(page[i].text)
    if kind in ("code", "table"):
        return end
    while end < len(page) and page[end].path == page[i].path:
        size += len(page[end].text) + 2
        if size > min(_MAX_RUN, limit) or _line_kind(page[end]) != kind:
            break
        end += 1
    return end


def _example(page: tuple[Block, ...], i: int, limit: int) -> Unit | None:
    block = page[i]
    j = i + 1
    if (
        block.kind != "prose"
        or j == len(page)
        or page[j].path != block.path
        or not block.text.endswith((":", ".", "!", "?"))
    ):
        return None
    colon = block.text.endswith(":")
    if colon:
        while j < len(page) and page[j].path == block.path and _GUTTER.fullmatch(page[j].text):
            j += 1
        if (
            j == len(page)
            or page[j].path != block.path
            or _line_kind(page[j]) not in ("code", "statement")
        ):
            j = i + 1
    kind = _line_kind(page[j])
    if kind in ("code", "table", "list"):
        if not colon and (is_list_item(block.text)):
            return None
    elif not colon or kind not in ("statement", "label", "step"):
        return None
    end = _run_end(page, j, kind, limit)
    if kind in ("step", "label") and end == j + 1:
        return None
    core = tuple(range(j, end))
    return Unit((i, *core), (core,))


def _caption(block: Block) -> bool:
    source = block.source or block.text
    return block.kind == "prose" and bool(NUMBERED_CAPTION.match(source)) and len(source) <= 300


def _captioned_tables(page: tuple[Block, ...], i: int) -> Unit | None:
    """A numbered caption ("Table 2: ...", maybe split for size) and the tables below it."""
    if not _caption(page[i]) or (i and page[i - 1].source == page[i].source):
        return None
    j = i + 1
    while j < len(page) and page[j].source == page[i].source and page[j].path == page[i].path:
        j += 1
    end = j
    while end < len(page) and page[end].kind == "table":
        # A table can already carry this caption as display context for a row excerpt.
        path = tuple(
            h for h in page[end].path if not (h.caption and h.word_start == page[i].word_start)
        )
        if path != page[i].path:
            break
        end += 1
    if end == j:
        return None
    tables = tuple(range(j, end))
    group = (*range(i, j), *tables)
    if notes := table_note_indices(page, end - 1):
        return Unit((*group, *notes), (group, tables))
    return Unit(group, (tables,))


# A printed line: long, one line, not a list item. A PDF can emit each as its own block.
_PRINTED_LINE = 60
_FURNITURE = re.compile(r"\d{1,4}|<!-- page \d+ -->|(?:Figure|Fig\.|Table|Exhibit) \d+[.:].*")
_MAX_FURNITURE = 8


# A note mark after a sentence ("issue.[1](#footnote-1)") does not leave it open. A wiki's
# mark is written "[\[3\]](url)", and its address can hold a page title in parentheses.
_NOTE_MARK = re.compile(
    r"(?:\[\\\[[^\]\n]{1,30}\\\]\]\((?:[^()\s]|\([^()\s]*\))*\)"
    r"|\\?\[+\d{1,3}\]?\([^)\s]*\)\]?|\[\^?\d{1,3}\]|\\?\])+$"
)


@per_reply
def _without_note_marks(text: str) -> str:
    return _NOTE_MARK.sub("", text)


def _open_line(block: Block) -> bool:
    if block.kind != "prose" or len(block.text) < _PRINTED_LINE:  # marks only shorten it
        return False
    text = block.text.rstrip()
    if text.endswith((")", "]")):  # every note mark ends with one of them
        text = _without_note_marks(text)
    return (
        len(text) >= _PRINTED_LINE
        and "\n" not in text
        and not is_list_item(text)
        and not text.endswith((".", "!", "?", ":"))
    )


def _continues(text: str) -> bool:
    # A printed line goes on in lower case, in parentheses or as another full line.
    return text[:1].islower() or text[:1] in "(\"'" or len(text) >= _PRINTED_LINE


def _continuation(page: tuple[Block, ...], i: int) -> int | None:
    """The block that continues the sentence block i leaves open, past page furniture."""
    j = i + 1
    while j < len(page) and j - i <= _MAX_FURNITURE and page[j].path == page[i].path:
        text = page[j].text
        if not _FURNITURE.fullmatch(text):
            # Across a page break or a float the sentence must visibly continue.
            joined = text[:1].islower() if j > i + 1 else _continues(text)
            ordinary = page[j].kind == "prose" and "\n" not in text and not is_list_item(text)
            return j if joined and ordinary else None
        j += 1
    return None


def _printed_paragraph(page: tuple[Block, ...], i: int, limit: int) -> Unit | None:
    """Lines of one printed paragraph, each its own block, read as that paragraph."""
    if not _open_line(page[i]) or (i and _open_line(page[i - 1])):
        return None
    pieces, piece, size = [], [i], len(page[i].text)
    last = i
    while _open_line(page[last]) and (j := _continuation(page, last)) is not None:
        size += len(page[j].text) + 2
        if size > min(2 * _MAX_RUN, limit):
            break
        if j != last + 1:
            pieces.append(tuple(piece))
            piece = []
        piece.append(j)
        last = j
    pieces.append(tuple(piece))
    indices = tuple(k for part in pieces for k in part)
    if len(indices) < 2:
        return None
    return Unit(indices, tuple(p for p in pieces if len(pieces) > 1))


_BOLD_LABEL = re.compile(r"\*\*[^*\n]+\*\*:?")


def _labelled_list(page: tuple[Block, ...], i: int, limit: int) -> Unit | None:
    """A label ("**Marginal rates for tax year 2026**") and the list items below it.

    Ranked in pieces, the first item was shown and the rest skipped as repeats of the
    same words (irs.gov brackets in an evidence reply).
    """
    label = page[i]
    text = label.text.strip()
    if label.kind != "prose" or not (_BOLD_LABEL.fullmatch(text) or text.endswith(":")):
        return None
    if "\n" in text or len(text) > 120:
        return None
    end, size = i + 1, len(text)
    fits = 0
    while end < len(page) and page[end].path == label.path and is_list_item(page[end].text):
        size += len(page[end].text) + 1
        if size > _MAX_RUN:
            break
        fits = end if size <= limit else fits
        end += 1
    if end - i < 3:
        return None
    pieces = (tuple(range(i, fits + 1)),) if i < fits < end - 1 else ()
    return Unit(tuple(range(i, end)), pieces)


_ENTRY_CHARS = 500


def _list_entry(page: tuple[Block, ...], i: int) -> Unit | None:
    """A short list item and the indented lines below it: a label with its value and date,
    or an event's day with its name and place.

    vaneck.com showed "- Total Net Assets" and skipped "$56.27B" and "as of November 25,
    2026" below it; agentconfs.com kept each event's date line and dropped its name
    (2026-11-26).
    """
    item = page[i]
    if item.kind != "prose" or not is_list_item(item.text) or item.text.startswith(" "):
        return None
    end, size = i + 1, len(item.text)
    while (
        end < len(page)
        and page[end].path == item.path
        and page[end].kind == "prose"
        and page[end].text.startswith("  ")
        and not is_list_item(page[end].text)
    ):
        size += len(page[end].text) + 2
        if size > _ENTRY_CHARS:
            return None
        end += 1
    return Unit(tuple(range(i, end))) if end > i + 1 else None


def _bound(
    page: tuple[Block, ...], i: int, limit: int, stamped: dict[int, tuple[int, ...]]
) -> Unit | None:
    """A labelled list, a list entry, or a value with the line that dates it."""
    if (listed := _labelled_list(page, i, limit)) or (entry := _list_entry(page, i)):
        return listed or entry
    # A value with the line that dates it, and its label (passage_stamps.py).
    return Unit(dated) if (dated := stamped.get(i)) else None


def units(page: tuple[Block, ...], hits: list[frozenset[str]], limit: int) -> Iterator[Unit]:
    facts = bindings(page)
    runs = value_runs(page)
    stamped = stamped_values(page)
    i = 0
    while i < len(page):
        if notes := table_note_indices(page, i):
            yield Unit((i, *notes), ((i,),))
            i = notes[-1] + 1
            continue
        if bound := _bound(page, i, limit, stamped):
            yield bound
            i = bound.indices[-1] + 1
            continue
        if (run := runs.get(i)) and not _example(page, i, limit):
            # Hours under their days, times under their label: one passage, or its start.
            yield Unit(run, (run[: (len(run) + 1) // 2],))
            i = run[-1] + 1
            continue
        if indices := facts.get(i):
            yield Unit(indices)
            i = indices[-1] + 1
            continue
        if captioned := _captioned_tables(page, i):
            yield captioned
            i = captioned.indices[-1] + 1
            continue
        if printed := _printed_paragraph(page, i, limit):
            yield printed
            # Page numbers and floating captions inside it still compete on their own.
            yield from (
                Unit((k,)) for k in range(i, printed.indices[-1]) if k not in printed.indices
            )
            i = printed.indices[-1] + 1
            continue
        if i + 1 == len(page) or page[i].path != page[i + 1].path:
            yield Unit((i,))
            i += 1
            continue
        unit = _example(page, i, limit)
        if unit and any(j in facts for j in unit.indices[1:]):
            unit = None
        if unit is None:
            end = i + 1
            if _line_kind(page[i]) == "statement":
                end = _run_end(page, i, "statement", limit)
            unit = Unit(tuple(range(i, end)))
        i = unit.indices[-1] + 1
        # An example and the paragraph explaining its result often answer the question
        # together. Require body evidence on both sides and stay inside the same section.
        if (
            page[i - 1].kind in ("code", "table")
            and i < len(page)
            and hits[i]
            and any(hits[j] for j in unit.indices)
            and page[i].path == page[i - 1].path
            and page[i].kind == "prose"
            and not page[i].text.endswith(":")
            and len(page[i].text) <= 450
            # A numbered caption introduces the table below it, not the one above.
            and not _caption(page[i])
        ):
            unit = Unit((*unit.indices, i), (unit.indices, *unit.alternatives, (i,)))
            i += 1
        yield unit


def _bridge(page: tuple[Block, ...], a: int, b: int) -> bool:
    if b != a + 2 or page[a + 1].path != page[a].path:
        return False
    middle = page[a + 1]
    # A short connecting sentence can carry a pronoun or an instruction between hits.
    return (
        middle.kind == "prose"
        and 2 <= middle.words <= 16
        and middle.text.endswith((".", "?", "!"))
        and not middle.text.startswith("[")
    )


def passages(
    page: tuple[Block, ...], anchors: Sequence[Unit], limit: int, copies: dict[int, str]
) -> Iterator[Unit]:
    run: list[int] = []
    size = room = 0
    for unit in anchors:
        first, last = unit.indices[0], unit.indices[-1]
        block = page[first]
        if not run and (last + 1 == len(page) or block.path != page[last + 1].path):
            yield unit
            continue
        # Preserve independently usable examples. Group short, supported prose up to one
        # paragraph's worth, with at most one intervening sentence at each join.
        small = len(unit.indices) == 1 and block.kind == "prose" and len(block.text) <= 300
        if not small:
            # A short preceding paragraph can state the problem the example solves.
            if (
                run
                and run[-1] == first - 1
                and page[run[-1]].path == block.path
                and size + sum(len(page[i].text) + 2 for i in unit.indices) <= room
            ):
                before = tuple(run)
                yield Unit((*before, *unit.indices), (unit.indices, *unit.alternatives, before))
            else:
                if run:
                    yield Unit(tuple(run))
                yield unit
            run = []
            continue
        bridge = bool(run) and _bridge(page, run[-1], first) and first - 1 not in copies
        extra = len(block.text) + 2 + (len(page[first - 1].text) + 2 if bridge else 0)
        if run and (
            page[run[-1]].path != block.path
            or (first != run[-1] + 1 and not bridge)
            or size + extra > room
            or (first in copies) != (run[-1] in copies)
        ):
            yield Unit(tuple(run))
            run = []
        if run and bridge:
            run.append(first - 1)
        if not run:
            room = min(_MAX_RUN, limit - sum(len(h.line) + 2 for h in block.path))
        size = size + extra if run else len(block.text)
        run.append(last)
    if run:
        yield Unit(tuple(run))
