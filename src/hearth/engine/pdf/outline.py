"""Turn a PDF's bookmark tree into headings placed at the text each bookmark points to."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from hearth.engine.pdf.structure import TextBlock
from hearth.engine.pdf.table_text import PdfTable

_MAX_LEVEL = 6  # Markdown has six heading levels.
_SHORT_LINES = 3  # Only short runs may differ from the normalized bookmark title.
_NUMBER_SLACK = 12  # Visible headings may prefix the bookmark title with "Chapter 3" or "1.2.".
_FUZZY = 0.9  # Similarity at which a heading with a lost glyph or two still matches.
_FUZZY_MIN = 8  # Short titles must match exactly; one wrong letter changes a short word.
_BULLET = re.compile(r"\s*[•●▪◦‣∙·\u2013-]")
_LABELS = ("chapter", "appendix", "section", "part", "annex")


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    """One bookmark as the PDF states it."""

    level: int  # 1 for top-level bookmarks.
    title: str
    page: int | None  # Zero-based page of the destination.
    y: float | None  # Top of the destination from the page top, when the bookmark says.


@dataclass(frozen=True, slots=True)
class Bookmark:
    level: int
    title: str
    y: float | None  # Top of the destination on its page, when the bookmark says.


@dataclass(frozen=True, slots=True)
class Heading:
    level: int
    text: str
    top: float
    source: TextBlock | None = None


Item = TextBlock | Heading | PdfTable


def bookmarks_by_page(
    entries: Iterable[OutlineEntry], page_count: int
) -> dict[int, tuple[Bookmark, ...]]:
    """Bookmarks grouped by zero-based page, in document order."""
    pages: dict[int, list[Bookmark]] = {}
    for entry in entries:
        text = " ".join(entry.title.split())
        if entry.page is None or not 0 <= entry.page < page_count or not text:
            continue
        pages.setdefault(entry.page, []).append(
            Bookmark(min(entry.level, _MAX_LEVEL), text, entry.y)
        )
    return {page: tuple(marks) for page, marks in pages.items()}


def _key(text: str) -> str:
    # Ligature glyphs, spacing and punctuation differ between bookmark titles and page text.
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _numbering(prefix: str) -> bool:
    return not prefix or any(ch.isdigit() for ch in prefix) or prefix.startswith(_LABELS)


def _close(text: str, title: str) -> bool:
    # Some fonts drop ligature glyphs from the text layer: "Defnitions" (pdf-nist-aes).
    if len(title) < _FUZZY_MIN or abs(len(text) - len(title)) > len(title) * (1 - _FUZZY):
        return False
    return SequenceMatcher(None, text, title, autojunk=False).ratio() >= _FUZZY


def _heading_lines(block: TextBlock, title: str, *, fuzzy: bool) -> int:
    """How many leading lines of the block spell the bookmark title, or 0."""
    joined = ""
    # An exact bookmark can wrap over many lines in a narrow column (IRS Pub. 15).
    # Its own length bounds the search. A longer block with extra text may be prose.
    lines = block.lines[:_SHORT_LINES] if fuzzy else block.lines
    for count, line in enumerate(lines, 1):
        joined += _key(line.text)
        if len(joined) > len(title) + _NUMBER_SLACK:
            break
        if count == 1 and _BULLET.match(line.text):
            return 0  # A list item that repeats a section title is not the heading.
        if fuzzy and _close(joined, title):
            return count
        if not fuzzy and joined.endswith(title):
            prefix = joined[: -len(title)]
            if joined == title or (count <= _SHORT_LINES and _numbering(prefix)):
                return count
    return 0


def _numbered(item: Item) -> bool:
    return isinstance(item, TextBlock) and bool(item.lines) and item.lines[0].text[:1].isdigit()


def split_block(block: TextBlock, count: int) -> tuple[TextBlock, ...]:
    if count >= len(block.lines):
        return (block,)
    parts = (block.lines[:count], block.lines[count:])
    return tuple(
        TextBlock(
            bbox=(
                min(line.bbox[0] for line in lines),
                min(line.bbox[1] for line in lines),
                max(line.bbox[2] for line in lines),
                max(line.bbox[3] for line in lines),
            ),
            lines=lines,
        )
        for lines in parts
    )


def _match(items: list[Item], mark: Bookmark) -> tuple[int, int, bool] | None:
    """The item index, heading line count and fuzziness of the text the bookmark names."""
    title = _key(mark.title)
    for fuzzy in (False, True):
        found = [
            (index, count)
            for index, item in enumerate(items)
            if isinstance(item, TextBlock) and (count := _heading_lines(item, title, fuzzy=fuzzy))
        ]
        if found:
            # A title can recur on its page; the destination point picks the one meant, and
            # without one a numbered line beats a list item with the same words (pdf-cam).
            y = mark.y
            found.sort(
                key=lambda hit: (
                    abs(_top(items[hit[0]]) - y) if y is not None else 0.0,
                    not _numbered(items[hit[0]]),
                )
            )
            return (*found[0], fuzzy)
    return None


def _place(items: list[Item], mark: Bookmark, start: int) -> tuple[list[Item], int]:
    if match := _match(items, mark):
        index, count, fuzzy = match
        block = items[index]
        assert isinstance(block, TextBlock)
        head, *rest = split_block(block, count)
        text = mark.title if fuzzy else " ".join(head.text.split())
        heading = Heading(mark.level, text, head.bbox[1], head)
        return [*items[:index], heading, *rest, *items[index + 1 :]], index + 1
    # No visible text matches: open the section where the destination points (or page top).
    y = mark.y if mark.y is not None else float("-inf")
    index = next(
        (i for i, item in enumerate(items) if i >= start and _top(item) >= y - 2),
        len(items),
    )
    heading = Heading(mark.level, mark.title, y)
    return [*items[:index], heading, *items[index:]], index + 1


def _top(item: Item) -> float:
    return item.bbox[1] if isinstance(item, TextBlock) else item.top


def apply_bookmarks(
    items: Sequence[TextBlock | PdfTable], marks: tuple[Bookmark, ...]
) -> tuple[Item, ...]:
    """Mark each bookmarked heading; one without visible text goes after the previous one."""
    placed: list[Item] = list(items)
    start = 0
    for mark in marks:
        placed, start = _place(placed, mark, start)
    return tuple(placed)
