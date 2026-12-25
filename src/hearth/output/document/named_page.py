"""The page of a PDF that the query names, whole, beside the passages.

"On page 72, what was the total?" says where the answer stands. Passages rank the whole document
by the words of the question, so they showed parts of that page, or of another one. The page is
counted by its position in the file, as in reading/pdf_named.py; a printed number can differ.
"""

import re
from typing import NamedTuple

from hearth.output.document.opening import without_repeats

_MARK = re.compile(r"^<!-- page (\d+)(?: \(OCR\))? -->$", re.M)
# Of 6,260 pages in 53 stored files 38 were longer; the median held 2,149 characters (2026-12-24).
_ROOM = 8000
# Where a page starts in the text of the file, and in passages quoted from it (blocks.py).
_PLACE = re.compile(r"^(?:<!-- page (\d+)(?: \(OCR\))? -->|\[page (\d+)\])$", re.M)
_SKIPPED = re.compile(r"\n*(\[… [\d,]+ words skipped …\])\s*\Z")


class NamedPage(NamedTuple):
    label: str
    text: str
    pages: tuple[int, ...] = ()


NONE = NamedPage("", "")


def named_page(markdown: str, query: str, room: int = _ROOM) -> NamedPage:
    """Empty when the query names no page that was read, or one that is blank or over `room`.

    A range is shown from its first page, as far as it fits.
    """
    marks = list(_MARK.finditer(markdown))
    if not marks:
        return NONE
    from hearth.reading.pdf_named import request  # noqa: PLC0415 - files with pages only

    wanted = request(query)
    if wanted is None:
        return NONE
    ends = [*(mark.start() for mark in marks[1:]), len(markdown)]
    pages: list[tuple[int, str]] = []
    size = 0
    for mark, end in zip(marks, ends, strict=True):
        if not wanted.first <= int(mark[1]) <= wanted.last:
            continue
        page = markdown[mark.start() : end].strip()
        size += len(page) + 2
        if size > min(room, _ROOM):
            break
        if page != mark[0]:
            pages.append((int(mark[1]), page))
    if not pages:
        return NONE
    first, last = pages[0][0], pages[-1][0]
    which = f"Page {first}" if first == last else f"Pages {first}-{last}"
    label = f"{which}, named in the query and counted by position in the file, whole:"
    text = "\n\n".join(page for _, page in pages)
    return NamedPage(label, text, tuple(number for number, _ in pages))


def _by_page(text: str) -> list[tuple[int, str]]:
    """The text cut where another page starts, each part with its page; 0 before the first."""
    marks = list(_PLACE.finditer(text))
    starts = [0, *(mark.start() for mark in marks)]
    numbers = [0, *(int(mark[1] or mark[2]) for mark in marks)]
    ends = [*starts[1:], len(text)]
    return [(n, text[a:b]) for n, a, b in zip(numbers, starts, ends, strict=True) if a < b]


def _less_named(passages: str, named: NamedPage) -> str:
    """The passages without what the named page repeats of itself. Other pages keep every line:
    a row or a short value that stands on both is a fact of each."""
    # The page stands where without_repeats expects a page's start.
    page = named.text + "\n"
    kept = ""
    number = 0
    for number, part in _by_page(passages):
        if number not in named.pages:
            kept += part
            continue
        gap = _SKIPPED.search(part)
        left = without_repeats(part[: gap.start()] if gap else part, page, len(page))
        kept += f"{left}\n\n" if left else ""
        if gap and kept and not _SKIPPED.search(kept):
            kept = f"{kept.rstrip()}\n\n{gap[1]}\n\n"
    # Nothing follows a gap that ended with the named page.
    return (_SKIPPED.sub("", kept) if number in named.pages else kept).rstrip("\n")


def beside(
    markdown: str, query: str, opening: str, passages: str, ceiling: int
) -> tuple[NamedPage, str, str]:
    """The named page, then the opening and the passages without what it shows.

    The page takes the room they leave under the reply's `ceiling`.
    """
    named = named_page(markdown, query, ceiling - len(opening) - len(passages))
    lines = {line.strip() for line in named.text.splitlines() if not _MARK.match(line)}
    parts = [*_by_page(opening), *_by_page(passages)]
    own = "\n".join(part for number, part in parts if number in named.pages)
    if lines <= {line.strip() for line in own.splitlines()} | {""}:
        return NONE, opening, passages
    opening = "".join(part for number, part in _by_page(opening) if number not in named.pages)
    return named, opening.rstrip(), _less_named(passages, named)
