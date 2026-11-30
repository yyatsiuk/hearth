"""A `batch_scrape` reply: each page as `scrape` renders it, the whole reply bounded.

Up to 100 pages at up to `max_chars_each` each could put hundreds of thousands of characters
into a model's context in one call. The reply is held to `BATCH_CHARS`, the bound
`batch_search` already keeps (search_output.py). A batch that fits prints exactly what it
printed before. One that does not gives each page a fair share: a page shorter than its
share keeps all of it and leaves the rest to longer pages. Every page keeps its status
line, and one line says how many pages were shortened and that `out_dir` writes them whole.
"""

from collections.abc import Sequence

from hearth.document_output import _bounded, _head, aggregate_document
from hearth.models import Document
from hearth.passage_history import History

# The bound batch_search keeps for a whole reply.
BATCH_CHARS = 60_000
# A page's own limit: scrape's default page size, and the most search and evidence take.
MAX_CHARS_EACH = 30_000
# A page shortened below this much text keeps only its address and status.
_MIN_TEXT = 200
# A status line kept alone is cut here, so 100 of them fit a fair share of the reply.
_STATUS_CHARS = 200
_KEPT = ("URL:", "Status:")
# Slack smaller than this is not worth another rendering of the page.
_GROW_MIN = 50


def render_batch(
    documents: Sequence[Document], max_chars_each: int = 8000, query: str | None = None
) -> str:
    seen: History = {}
    pages = [
        f"## {index}\n" + aggregate_document(doc, max_chars_each, query, seen)
        for index, doc in enumerate(documents, 1)
    ]
    text = "\n\n".join(pages)
    if len(text) <= BATCH_CHARS:
        return text
    return _fitted(documents, [len(page) for page in pages], max_chars_each, query)


def _note(shortened: int, total: int) -> str:
    return (
        f"Shortened to fit {BATCH_CHARS:,} characters: {shortened} of {total} pages. "
        "Pass out_dir (CLI: -o) to write every page whole."
    )


def _fitted(documents: Sequence[Document], sizes: list[int], limit: int, query: str | None) -> str:
    note = _note(len(documents), len(documents))  # the longest the note can be
    room = BATCH_CHARS - len(note) - 2 * len(documents)
    seen: History = {}
    pages: list[str] = []
    shortened = 0
    for index, (doc, share) in enumerate(zip(documents, _shares(sizes, room), strict=True), 1):
        page, cut = _page(index, doc, limit, query, seen, share)
        pages.append(page)
        shortened += cut
    return "\n\n".join((_note(shortened, len(documents)), *pages))


def _shares(sizes: list[int], room: int) -> list[int]:
    """Each page's share of `room`: what it needs up to an equal part of what is left."""
    shares = [0] * len(sizes)
    left = room
    for done, index in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        shares[index] = min(sizes[index], left // (len(sizes) - done))
        left -= shares[index]
    return shares


def _page(
    index: int, doc: Document, limit: int, query: str | None, seen: History, share: int
) -> tuple[str, bool]:
    """The page within `share` characters, and whether it had to be shortened."""
    head = f"## {index}\n"
    size, kept = limit, None
    # Shrink by the excess until the page fits, then grow once into what is left: the text
    # is cut at line and word ends, so one estimate can leave a few hundred characters.
    for _ in range(8):
        # Passages shown are remembered only once the page that shows them is kept.
        history = seen.copy()
        page = head + aggregate_document(doc, size, query, history)
        if len(page) <= share:
            kept = (page, history, size)
            grown = min(limit, size + share - len(page))
            if grown - size < _GROW_MIN:
                break
            size = grown
        elif kept is not None:
            break
        else:
            size -= len(page) - share
            if size < _MIN_TEXT:
                break
    if kept is None:
        lines = [_bounded(line, _STATUS_CHARS) for line in _head(doc, query)]
        return head + "\n".join(line for line in lines if line.startswith(_KEPT)), True
    page, history, used = kept
    seen.update(history)
    return page, used < limit
