"""A `batch_scrape` reply: each page as `scrape` renders it, the whole reply bounded.

Up to 100 pages at up to `max_chars_each` each could put hundreds of thousands of characters
into a model's context in one call. The reply is held to `BATCH_CHARS`, the bound
`batch_search` keeps at the most (search/batch_output.py). A batch that fits prints exactly what it
printed before. One that does not gives the pages, in order, an equal part of the room
still left: a page that needs less keeps all of it, and what a page leaves goes to the pages
after it. Every page keeps its status line; a page left without text says so. One line says
how many pages were shortened and that `out_dir` writes them whole.
"""

from collections.abc import Sequence
from contextlib import nullcontext

from hearth.answers.passages.history import History
from hearth.models import Document
from hearth.output.document import _head, aggregate_document
from hearth.output.lean_tables import agent_tables
from hearth.output.reply_text import _bounded
from hearth.reply_memo import one_reply
from hearth.tools.caller import notice_budget, words

# The most a batch_search reply may be asked to hold too.
BATCH_CHARS = 60_000
# A page's own limit: scrape's default page size, and the most search and evidence take.
MAX_CHARS_EACH = 30_000
# A page shortened below this much text keeps only its address and status.
_MIN_TEXT = 200
# A status line kept alone is cut here, so 100 of them fit a fair share of the reply.
_STATUS_CHARS = 200
_KEPT = ("URL:", "Status:")
# A page's search stops this close to its share (or a fiftieth of it, if more).
_CLOSE = 50
# Renderings tried per shortened page after its whole one and its shortest. With a query, one
# rendering of docs.python.org's 270,000-character os.html took 69 ms (2026-11-30).
_PROBES = 10


@one_reply()
def render_batch(
    documents: Sequence[Document], max_chars_each: int = 8000, query: str | None = None
) -> str:
    try:
        return _reply(documents, max_chars_each, query)
    except Exception:
        # Only now is each page laid out on its own, to find the ones that cannot be.
        checked = [_checked(doc, max_chars_each, query) for doc in documents]
        if all(new is old for new, old in zip(checked, documents, strict=True)):
            raise
        return _reply(checked, max_chars_each, query)


def _checked(doc: Document, max_chars_each: int, query: str | None) -> Document:
    # Loaded for a failure only: a client that prints replies starts without the readers.
    from hearth.reading.pages import failed_document, log_page_error  # noqa: PLC0415

    try:
        aggregate_document(doc, max_chars_each, query, {}, shorten_links=True)
    except Exception as exc:
        kind = log_page_error("page_render_failed", exc)
        error = f"The page was read, but laying it out in this reply failed ({kind})."
        return failed_document(doc.url, error)
    return doc


def _reply(documents: Sequence[Document], max_chars_each: int, query: str | None) -> str:
    # A narrowly fitting batch can have a longer quoted CLI section selector.
    # Prefer the established cuts and still enforce the wire cap in that case.
    for sizing_context in (notice_budget(), nullcontext()):
        with sizing_context:
            limits, shortened = _limits(documents, max_chars_each, query)
        seen: History = {}
        pages = [_note(shortened, len(documents))] if shortened else []
        for i, (doc, limit) in enumerate(zip(documents, limits, strict=True), 1):
            head = f"## {i}\n"
            pages.append(
                _left_out(head, doc, query)
                if limit is None
                else head + aggregate_document(doc, limit, query, seen, shorten_links=True)
            )
        text = "\n\n".join(pages)
        if len(text) <= BATCH_CHARS:
            return agent_tables(text)
    raise AssertionError("batch exceeded its measured reply size")


def _limits(
    documents: Sequence[Document], max_chars_each: int, query: str | None
) -> tuple[list[int | None], int]:
    limits: list[int | None] = [max_chars_each] * len(documents)
    shortened = 0
    measured: History = {}
    sizes = [
        len(f"## {i}\n")
        + len(aggregate_document(doc, max_chars_each, query, measured, shorten_links=True))
        for i, doc in enumerate(documents, 1)
    ]
    if sum(sizes) + 2 * (len(sizes) - 1) > BATCH_CHARS:
        return _fitted(documents, sizes, max_chars_each, query)
    return limits, shortened


def _note(shortened: int, total: int) -> str:
    step = words('Call save(urls, path="pages")', "Pass -o DIR")
    return (
        f"Shortened to fit {BATCH_CHARS:,} characters: {shortened} of {total} pages. "
        f"{step} to write every page whole."
    )


def _fitted(
    documents: Sequence[Document], sizes: list[int], limit: int, query: str | None
) -> tuple[list[int | None], int]:
    total = len(documents)
    left = BATCH_CHARS - len(_note(total, total)) - 2 * total
    # What each page needs at the least: its address and status alone.
    least = [len(_left_out(f"## {i}\n", doc, query)) for i, doc in enumerate(documents, 1)]
    seen: History = {}
    limits: list[int | None] = []
    shortened = 0
    for index, doc in enumerate(documents, 1):
        # Shared again for each page, so what a page leaves unused goes to the pages after it.
        share = _share(sizes[index - 1 :], left)
        # A page with no room for text in its share may take the least text from the pages
        # after it while each keeps room for its status: the caller's first pages first.
        most = left - sum(least[index:])
        page, chosen = _page(index, doc, limit, query, seen, (share, most))
        limits.append(chosen)
        shortened += chosen != limit
        left -= len(page)
    return limits, shortened


def _share(sizes: Sequence[int], left: int) -> int:
    """The first page's share of `left`: an equal part of what the other pages leave.

    A page that needs less than an equal part (its whole rendering is shorter) keeps what it
    needs, and the rest is split evenly. The first page may use all of its part: passages
    shown on earlier pages can make its rendering differ from the first one.
    """
    room, waiting = left, len(sizes)
    for size in sorted(sizes[1:]):
        if size * waiting >= room:
            break
        room, waiting = room - size, waiting - 1
    return room // waiting


def _page(
    index: int,
    doc: Document,
    limit: int,
    query: str | None,
    seen: History,
    room: tuple[int, int],
) -> tuple[str, int | None]:
    """The page within its share (`room`: its share and the most it may borrow up to), and
    whether it had to be shortened."""
    head, (share, most) = f"## {index}\n", room
    whole = _render(head, doc, limit, query, seen)
    if len(whole[0]) <= share:
        seen.update(whole[1])
        return whole[0], limit
    fitted = _fit(head, doc, (limit, len(whole[0])), query, seen, share)
    if fitted is None and most > share:
        least = _render(head, doc, min(_MIN_TEXT, limit), query, seen)
        fitted = least if len(least[0]) <= most else None
    if fitted is None:
        return _left_out(head, doc, query), None
    seen.update(fitted[1])
    return fitted[0], fitted[2]


def _render(
    head: str, doc: Document, size: int, query: str | None, seen: History
) -> tuple[str, History, int]:
    # Passages shown are remembered only once the page that shows them is kept.
    history = seen.copy()
    return head + aggregate_document(doc, size, query, history, shorten_links=True), history, size


def _fit(
    head: str,
    doc: Document,
    over: tuple[int, int],
    query: str | None,
    seen: History,
    share: int,
) -> tuple[str, History, int] | None:
    """The rendering with the most text within `share`; None when even the least is over.

    Text is cut at the last paragraph or line end inside its limit, so a page's length moves
    in steps as the limit falls. Lowering the limit by the overshoot could leave the same cut:
    eight such tries left three of twelve docs.python.org pages with no text and a quarter of
    the reply unused (2026-11-30). The limit is searched between one that fits and one that
    does not (`over`: the limit and its length), by turns interpolated and halved.
    """
    lo = min(_MIN_TEXT, over[0])
    best = _render(head, doc, lo, query, seen)
    if len(best[0]) > share:
        return None
    lo_len, (hi, hi_len) = len(best[0]), over
    close = max(_CLOSE, share // 50)
    for probe in range(_PROBES):
        if hi - lo <= 1 or share - lo_len <= close:
            break
        guess = (
            lo + (share - lo_len) * (hi - lo) // max(1, hi_len - lo_len)
            if probe % 2 == 0
            else (lo + hi) // 2
        )
        size = min(hi - 1, max(lo + 1, guess))
        trial = _render(head, doc, size, query, seen)
        if len(trial[0]) <= share:
            best, lo, lo_len = trial, size, len(trial[0])
        else:
            hi, hi_len = size, len(trial[0])
    return best


def _left_out(head: str, doc: Document, query: str | None) -> str:
    """The address and status alone, saying what was left out and how to get it."""
    lines = [_bounded(line, _STATUS_CHARS) for line in _head(doc, query)]
    kept = [line for line in lines if line.startswith(_KEPT)]
    what = "Its text was" if doc.ok else "The rest of its status was"
    step = words("Scrape this URL to read it.", "Run hearth scrape URL.")
    kept.append(f"{what} left out to fit this reply. {step}")
    return head + "\n".join(kept)
