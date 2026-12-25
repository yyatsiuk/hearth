"""A reply taken from a page that is still loading never calls what it shows the whole page."""

import re

import pytest

from hearth.daemon.early_reads import standing_passage
from hearth.models import Document
from hearth.output.document import render_document
from hearth.reading.continuation import READ_WHILE_LOADING as META
from hearth.reading.focus import Focus
from tests.support.fake_engine import page
from tests.unit.test_reply_opening import FIRST, LABEL, URL, filler, long_page

QUERY = "how long is the warranty"
SHORT = f"{FIRST}\n\n{filler(80)}\n\n## Warranty\n\nThe warranty lasts seven years."
TINY = "## Warranty\n\nThe warranty lasts seven years."
WHOLE = re.compile(r"\bwhole\b|\bIt is short\b|\bentire\b|\bcomplete\b", re.I)


def _loading(doc: Document) -> Document:
    return doc.model_copy(update={"meta": {**doc.meta, META: "true"}})


def _own_words(reply: str) -> str:
    """The reply without the page's text and the last line, which says how to save the page."""
    own = re.sub(r"--- page content.*?--- end of page content[^\n]*", "", reply, flags=re.S)
    return re.sub(r"^.* to write the whole page\.$", "", own, flags=re.M)


@pytest.mark.parametrize("text", [SHORT, TINY])
def test_a_short_page_read_while_loading_is_not_called_whole(text: str) -> None:
    finished = render_document(page(URL, text=text), query=QUERY)
    assert "Showing the whole document" in finished
    early = render_document(_loading(page(URL, text=text)), query=QUERY)
    assert "seven years" in early and not WHOLE.search(_own_words(early))
    assert "Showing all the text read so far" in early


def test_a_long_page_read_while_loading_counts_only_the_words_read_so_far() -> None:
    reply = render_document(_loading(long_page()), query=QUERY)
    first = next(line for line in reply.splitlines() if line.startswith("Passages for"))
    assert LABEL in reply and "words read so far" in first
    assert not WHOLE.search(_own_words(reply))
    assert "read so far" not in render_document(long_page(), query=QUERY)


def test_the_status_line_does_not_give_the_words_as_the_pages() -> None:
    reply = render_document(_loading(page(URL, text=TINY)), query=QUERY)
    status = next(line for line in reply.splitlines() if line.startswith("Status:"))
    assert "words read so far" in status


def test_the_opening_alone_never_makes_an_early_answer() -> None:
    # Both pages would be shown whole or from their start; neither holds what is asked.
    focus = Focus("which ferry sails to Gotland on Sunday morning", 40_000)
    assert standing_passage(focus, page(URL, text=SHORT)) is None
    assert standing_passage(focus, long_page()) is None
    asked = standing_passage(Focus(QUERY, 40_000), long_page())
    assert asked is not None and FIRST not in asked
