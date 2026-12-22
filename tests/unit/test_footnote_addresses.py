"""Quoted passages write a footnote mark without its address (DESIGN section 8)."""

import re
from datetime import UTC, datetime

import pytest

from hearth.answers.evidence.compose import render
from hearth.models import Document, SearchResponse, SearchResult
from hearth.output.document import render_document
from hearth.output.link_text import PageLinks, shorten
from tests.support.fake_engine import page

PAGE = "https://docs.example.org/guide/intro"
OTHER = "https://docs.example.org/guide/other#n1"
NOTES = PageLinks.footnotes(PAGE, PAGE)
_BODY = re.compile(
    r"--- page content \(untrusted; token=\w+\) ---\n(.*?)\n--- end of page content", re.S
)


@pytest.mark.parametrize(
    ("link", "mark"),
    [
        (f"[\\[23\\]]({PAGE}#cite_note-23)", "[23]"),
        (f"[23]({PAGE}#n23)", "[23]"),
        (f'[\\[23\\]]({PAGE}#n23 "A title")', "[23]"),
        ("[\\[23\\]](#n23)", "[23]"),
        # The reader's form for a raised number: the brackets stand outside the link.
        (f"\\[[2]({PAGE}#fn2)\\]", "\\[2\\]"),
        (f"[\\[b\\]]({PAGE}#nb)", "[b]"),
        (f"[b]({PAGE}#nb)", "[b]"),
        (f"[\\[note 3\\]]({PAGE}#n3)", "[note 3]"),
        (f"[note 3]({PAGE}#n3)", "[note 3]"),
    ],
)
def test_a_footnote_mark_into_the_page_loses_its_address(link: str, mark: str) -> None:
    assert shorten(f"A claim.{link} More.", NOTES).text == f"A claim.{mark} More."


def test_a_bare_label_takes_no_brackets_where_nothing_could_join_it() -> None:
    text = f"See [3]({PAGE}#s3) and ([4]({PAGE}#s4))."
    assert shorten(text, NOTES).text == "See 3 and (4)."


def test_marks_side_by_side_do_not_become_a_new_link() -> None:
    text = f"A claim.[\\[1\\]]({PAGE}#a)[\\[2\\]]({PAGE}#b)(see)"
    assert shorten(text, NOTES).text == "A claim.\\[1\\]\\[2\\](see)"


def test_everything_but_a_footnote_mark_into_the_page_is_kept() -> None:
    kept = (
        f"[\\[1\\]]({OTHER}) [\\[1\\]](https://far.example.net/x#n1) "
        f"[the method]({PAGE}#method) [\\[edit\\]]({PAGE}#edit) [ab]({PAGE}#ab) "
        f"[see note 3]({PAGE}#n3) [1.5]({PAGE}#v) [\\[2\\]]({PAGE}) [^]({PAGE}#back) "
        f"[\\[2\\]]({PAGE}?page=2#n2) [\\[2\\]]({PAGE}#/south) [\\[2\\]](#/south) "
        f"[2\\]]({PAGE}#n2) ![\\[2\\]]({PAGE}#n2) `[\\[2\\]]({PAGE}#n2)` [Top]({PAGE}#top)\n"
        f"```\n[\\[2\\]]({PAGE}#n2)\n```\n"
    )
    result = shorten(kept, NOTES)
    assert result.text == kept
    assert not result.rooted and not result.same_page


def _doc(markdown: str, **meta: str) -> Document:
    return Document(
        url=PAGE,
        final_url=PAGE,
        status="ok",
        markdown=markdown,
        fetched_at=datetime.now(UTC),
        meta=meta,
    )


def _guide(notes: bool = True, paragraphs: int = 40) -> str:
    def mark(name: str) -> str:
        return f"[\\[{name}\\]]({PAGE}#cite_note-{name})" if notes else f"[{name}]"

    return "\n\n".join(
        f"## Part {i}\n\nPart {i} describes the widget protocol.{mark(str(i))} "
        f"It keeps the order of every frame.{mark('a')} "
        f"See [Widget {i}]({OTHER}-{i})."
        for i in range(paragraphs)
    )


def _parts(reply: str) -> list[int]:
    return [int(n) for n in re.findall(r"^Part (\d+) describes", reply, re.M)]


def test_a_query_reply_without_short_links_drops_the_mark_addresses_and_reuses_the_room() -> None:
    reply = render_document(_doc(_guide()), 1500, query="widget protocol")
    bare = render_document(_doc(_guide(notes=False)), 1500, query="widget protocol")
    body = _BODY.search(reply)
    assert body and len(body.group(1)) <= 1500
    assert "cite_note" not in reply and "[0]" in body.group(1)
    # Other links of the same reply keep their whole addresses: only the marks changed.
    assert f"[Widget 0]({OTHER}-0)" in body.group(1)
    assert "links to this page" not in reply
    assert len(_parts(reply)) == len(_parts(bare))


def test_the_offset_of_a_quoted_passage_still_counts_the_stored_page() -> None:
    doc = _doc(_guide())
    reply = render_document(doc, 1500, query="Part 30 describes")
    offset = re.search(r"offset=(\d+)", reply)
    assert offset and doc.markdown[int(offset.group(1)) :].startswith(("Part 30", "## Part 30"))
    assert "cite_note" not in reply


def test_a_read_without_a_query_keeps_the_mark_addresses() -> None:
    markdown = _guide(paragraphs=3) + "\n\nA local one.[\\[9\\]](#n9)"
    doc = _doc(markdown)
    assert markdown in render_document(doc, 5000)
    assert "[\\[9\\]](#n9)" in render_document(doc, 5000, shorten_links=True)
    asked = render_document(doc, 5000, query="local", shorten_links=True)
    assert "A local one.[9]" in asked
    assert doc.markdown == markdown


def _evidence(doc: Document, max_chars: int, *, named: bool = False) -> str:
    listing = SearchResult(url=PAGE, title="Widget manual", snippet="")
    response = SearchResponse(query="widget protocol", results=(listing,))
    reply = render(response, [doc], "widget protocol", max_chars, named=named)
    assert len(reply) <= max_chars
    return reply


def test_evidence_drops_the_mark_addresses_and_quotes_more_in_the_same_limit() -> None:
    reply = _evidence(page(PAGE, text=_guide()), 2000)
    bare = _evidence(page(PAGE, text=_guide(notes=False)), 2000)
    assert "cite_note" not in reply and "[0]" in reply
    assert len(_parts(reply)) == len(_parts(bare))


def test_evidence_keeps_a_mark_that_leads_to_another_page() -> None:
    text = f"# Widgets\n\nThe widget protocol has two frames.[\\[1\\]]({OTHER})"
    text += f"[\\[2\\]]({PAGE}#cite_note-2)"
    reply = _evidence(page(PAGE, text=text), 2000)
    assert f"[\\[1\\]]({OTHER})" in reply
    assert "cite_note" not in reply and "[2]" in reply


def test_a_named_page_that_fits_without_the_mark_addresses_is_shown_whole() -> None:
    markdown = _guide(paragraphs=12)
    reply = _evidence(page(PAGE, text=markdown), 2200, named=True)
    assert "cite_note" not in reply
    assert _parts(reply) == list(range(12))


def test_evidence_table_rows_lose_the_mark_addresses() -> None:
    rows = "\n".join(
        f"| widget {i} | protocol {i}[\\[{i}\\]]({PAGE}#cite_note-{i}) |" for i in range(5)
    )
    text = f"| name | protocol |\n| --- | --- |\n{rows}"
    doc = page(PAGE, text=text).model_copy(update={"meta": {"table_lookup": "true"}})
    reply = _evidence(doc, 2000)
    assert "cite_note" not in reply and "protocol 3[3]" in reply
