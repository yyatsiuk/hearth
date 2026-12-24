"""The text a page shows outside its main text, kept beside it for a read with a query.

A byline, a like count, an opening hour in the footer or the "previous post" line can be the
answer, and the main text leaves them out. On 160 practice questions (2026-12-24) the fact of 12
stood there; an agent got it only with a second load of the page in `mode=full`. The page is
already loaded: its full reading, less the lines of the main one, is kept in the document's
`meta` (output/document/outside.py picks from it). Nothing else about the document changes.
"""

import logging
import re
from collections.abc import Callable

from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import current_focus
from hearth.request_context import glancing

log = logging.getLogger(__name__)

META = "outside_main"
# 10 of the 12 pages held 1 to 6 KB outside the main text, the two others 22 and 63 KB.
_CAP = 40_000
_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")


def _bare(line: str) -> str:
    """The words of a line, so that a link, a list mark or a heading mark makes no difference."""
    return re.sub(r"[\W_]+", " ", _LINK.sub(r" \1 ", line)).strip().casefold()


def outside_text(full: str, main: str) -> str:
    """The full reading's lines that the main one lacks. A blank line marks left-out text."""
    held = {_bare(line) for line in main.splitlines()}
    # A menu repeats the title, and a card the first words of a paragraph.
    everything = " " + " ".join(line for line in map(_bare, main.splitlines()) if line) + " "
    kept: list[str] = []
    size, gap, seen = 0, False, set[str]()
    for line in full.splitlines():
        if not line.strip():
            continue
        bare = _bare(line)
        if not bare or bare in held or bare in seen or f" {bare} " in everything:
            gap = True
            continue
        size += len(line) + 2
        if size > _CAP:
            break
        seen.add(bare)
        if gap and kept:
            kept.append("")
        kept.append(line.strip())
        gap = False
    return "\n".join(kept)


def with_outside_text(
    document: Document, options: ScrapeOptions, read: Callable[[ScrapeOptions], Document]
) -> Document:
    """The document with the text outside its main text; `read` reads the same capture again."""
    if (
        not document.ok
        or document.content_type != "html"
        or options.mode != "main"
        or options.screenshots
        or glancing.get()
        # The second reading costs more than the first; only a query's reply uses it.
        or current_focus.get() is None
    ):
        return document
    try:
        full = read(options.model_copy(update={"mode": "full"}))
    except (ValueError, RecursionError) as exc:
        # The main text has been read; what stands around it is an extra.
        log.warning("The text outside the main text was not read: %s", type(exc).__name__)
        return document
    text = outside_text(full.markdown, document.markdown) if full.ok else ""
    if not text:
        return document
    return document.model_copy(update={"meta": {**document.meta, META: text}})
