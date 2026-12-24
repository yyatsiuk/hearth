"""The word counts of a section reply describe the words shown, not the whole page."""

import re

import pytest

from hearth.answers.passages.counts import visible_text, visible_words
from hearth.models import DocStats, ScrapeOptions
from hearth.output.render import render_document
from hearth.reading.continuation import paginating
from tests.support.fake_engine import page
from tests.support.passages_only import passages_only

URL = "https://example.com/guide"
BODY = re.compile(r"--- page content \(untrusted; token=([0-9a-f]{32})\) ---\n(.*?)\n--- end", re.S)
COUNT = re.compile(r"showing (about )?([\d,]+) of ([\d,]+) words")


def guide(filler_words: int, usage_words: int) -> str:
    intro = " ".join(f"intro{i}" for i in range(filler_words))
    usage = " ".join(f"setup{i}" for i in range(usage_words))
    return f"# Guide\n\n{intro}\n\n## Usage\n\nThe flash size is {usage}\n\n## Other\n\n{intro}\n"


def counts(text: str) -> tuple[int, int, int]:
    found = COUNT.search(text)
    assert found
    shown_body = BODY.search(text)
    assert shown_body
    return (
        int(found[2].replace(",", "")),
        int(found[3].replace(",", "")),
        len(shown_body[2].split()),
    )


def test_a_whole_section_is_counted_by_its_own_words() -> None:
    doc = page(URL, text=guide(3000, 120))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 6300})})
    reply = render_document(doc, query="flash size", section="Usage")
    assert (
        "Showing the whole section (125 words). "
        "The query's words appear in the section, which fits the passage budget."
    ) in reply
    assert "setup119" in reply and "intro0" not in reply


def test_a_section_cut_short_counts_its_own_total() -> None:
    doc = page(URL, text=guide(500, 900))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1900})})
    shown, total, body = counts(render_document(doc, 1500, query="flash size", section="Usage"))
    assert shown < total
    assert abs(shown - body) <= body * 0.05
    assert 880 <= total <= 960


def test_a_clipped_page_counts_visible_words_and_keeps_the_status_total() -> None:
    text = '## Usage\n\n1. [**Read** guide](https://example.com/target "link title")\n2. 東京'
    doc = page(URL, text=text + "\n\n## Other\n\n" + "extra " * 100)
    for total, expected in ((434, 5), (3, 3), (0, 0)):
        reply = render_document(
            doc.model_copy(update={"stats": DocStats(words=total)}), 180, query="Usage"
        )
        assert f"showing about {expected} of {total} words" in reply
        assert f" · {total} words · " in reply


def test_only_the_requested_sections_visible_words_contribute() -> None:
    markdown = '## Usage\n\n1. [Open form](guide "extra hidden title")\n\n## Other\n\nOther words'
    doc = page(URL, text=markdown).model_copy(update={"stats": DocStats(words=734)})
    reply = render_document(doc, query="form", section="Usage")
    assert " · 734 words · " in reply and "Showing the whole section (3 words)" in reply


def test_shown_count_comes_from_the_quoted_body_after_image_filtering() -> None:
    markdown = "## 안내\n\n[[Image: 지도 미리보기]](https://example.com/map)\n\n- 주소: 광장 앞"
    doc = page(URL, text=markdown).model_copy(update={"stats": DocStats(words=434)})
    reply = render_document(doc, query="주소")
    body = BODY.search(reply)
    assert body and "광장 앞" in body[2] and "Image:" not in body[2]
    assert "showing about 7 of 434 words" in reply


def test_complete_cjk_table_uses_the_exact_status_even_when_markdown_count_differs() -> None:
    markdown = "# Rates\n\n| City | Cost |\n| --- | --- |\n| 北京 | $21 |"
    doc = page(URL, text=markdown).model_copy(update={"stats": DocStats(words=17)})
    reply = render_document(doc, 3000, query="Cost for 北京")
    assert markdown in reply and "Showing the whole document (17 words)." in reply


def test_a_whole_received_fragment_is_still_only_part_of_the_page() -> None:
    doc = page(URL, text="Read the guide.")
    doc = doc.model_copy(
        update={
            "stats": DocStats(words=100),
            "diagnostics": doc.diagnostics.model_copy(
                update={"warnings": ("Document truncated at character 15",)}
            ),
        }
    )
    reply = render_document(doc, query="guide")
    assert "showing about 3 of 100 words in the received part" in reply


def test_table_header_repeated_across_a_gap_cannot_borrow_words_from_omitted_rows() -> None:
    rows = "\n".join(f"| k{i} | line omitted |" for i in range(16))
    markdown = (
        "## Values\n\n| Key | Value |\n| --- | --- |\n| alpha | singular first |\n"
        f"{rows}\n| omega | singular final |\n\n## Other\n\nWords Key Value Values and so on."
    )
    doc = page(URL, text=markdown).model_copy(update={"stats": DocStats(words=90)})
    reply = render_document(doc, 200, query="singular")
    assert reply.count("| Key | Value |") == 2
    assert "showing about 9 of 90 words." in reply


def test_visible_count_preserves_inline_words_and_reads_cell_boundaries() -> None:
    markdown = (
        "| Item | Cost |\n|---|---|\n|[pre**fix**][page]|four<br>five|\n\n"
        "1. `literal code` plus A<sup>2</sup>.\n\n"
        '[page]: https://example.com/path "hidden title words"'
    )
    assert visible_words(markdown) == 9
    assert visible_words("Read this\x0bline") == 3
    # The parser never sees a control that Python splits words on: lxml's Windows build drops it.
    assert visible_text("Read this\x0bline\x1cmore").split() == ["Read", "this", "line", "more"]
    assert "\x0b" not in visible_text("Read this\x0bline")
    assert visible_words("<!DOCTYPE html>") == 0
    assert visible_words('Read <span style="display: none">extra words here</span> this.') == 2


def test_record_header_counts_the_assembled_citation_once() -> None:
    summary = "# Permit\n\nPublic register\n\nPublished today"
    markdown = summary + "\n\n## Details\n\nPublic register\n\nCovered lakes and rivers."
    doc = page(URL, text=markdown).model_copy(
        update={"meta": {"record_summary_chars": str(len(summary))}, "stats": DocStats(words=12)}
    )
    reply = render_document(doc, query="rivers")
    assert reply.count("Public register") == 1
    assert "showing about 10 of 12 words." in reply


def test_whole_query_reply_reports_the_match_in_preformatted_text() -> None:
    text = "# Price index\n\n```\nAll items rose in the last twelve months.\n```"
    reply = render_document(page(URL, text=text), query="all items last twelve months")
    assert text in reply
    assert "Showing the whole document" in reply
    assert "The query's words appear on the page, which fits the passage budget." in reply
    assert "Passages for" not in reply


def test_query_matching_table_cells_returns_the_whole_page() -> None:
    text = (
        "# Runtime support\n\n| Runtime | Stage |\n| --- | --- |\n"
        "| Python versions 1.x | end-of-life |\n| Python versions 2.x | development |"
    )
    doc = page(URL, text=text)
    reply = render_document(doc, len(text), query="end-of-life Python versions")
    body = BODY.search(reply)
    assert body and body[2] == text
    assert "The query's words appear on the page, which fits the passage budget." in reply
    assert "Nothing matched the query." in render_document(doc, query="garnet tulip orchard")


def test_whole_page_does_not_confirm_an_answer_to_a_contact_question() -> None:
    text = "This page contains a short example for use in manuals."
    doc = page(URL, text=text).model_copy(update={"stats": DocStats(words=10)})
    query = "Who wrote this page and how can a reader contact the author?"
    reply = render_document(doc, query=query)
    assert (
        "Showing the whole document (10 words). "
        "No passage stood out, and the page fits the passage budget."
    ) in reply
    body = BODY.search(reply)
    assert body and body[2] == text


def test_whole_posting_can_answer_with_different_words_or_exceed_the_budget() -> None:
    text = "**Job posting**\n- **Pay** 42 coins\n\n*Posting facts from this page's own record.*"
    doc = page(URL, text=text)
    reply = render_document(doc, len(text) - 1, query="pay")
    assert text in reply and "No single passage stood out." in reply
    assert "No passage stood out, and the page fits the passage budget." in render_document(
        doc, len(text), query="salary"
    )


def test_whole_match_can_lack_a_literal_query_word() -> None:
    for text, query in (
        ("C is an interesting language.", "C#"),
        ("charcoal <svg><metadata>satellite</metadata></svg>", "charcoal satellite"),
    ):
        reply = render_document(page(URL, text=text), query=query)
        assert "No passage stood out, and the page fits the passage budget." in reply


def test_legacy_spreadsheet_preview_is_not_called_a_whole_workbook() -> None:
    text = (
        "## Sheet: Prices (701 rows x 2 columns)\n\n| Item | Price |\n|---|---|\n| Book | 3 |"
        "\n\nShowing the first 200 rows and 30 columns; the rest of the sheet is not included."
    )
    book = page(URL, text=text).model_copy(update={"content_type": "office"})
    reply = render_document(book, query="the rest of the sheet")
    assert "Showing the whole spreadsheet preview" in reply
    assert "This format has no passages." in reply
    assert "Passages for" not in reply


def test_whole_extracted_text_does_not_claim_missing_comments_were_read() -> None:
    doc = page(URL, text="One comment about permits.")
    doc = doc.model_copy(
        update={
            "diagnostics": doc.diagnostics.model_copy(update={"warnings": ("incomplete_comments",)})
        }
    )
    reply = render_document(doc, query="permits")
    assert "Showing all the text read" in reply and "whole document" not in reply
    assert "The query's words appear in the text read, which fits the passage budget." in reply


def test_full_view_explains_why_it_keeps_weaker_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    passages_only(monkeypatch)
    question = "habitat survey permits renewal"
    filler = "Field workers review the printed guidance before starting. " * 32
    content = "\n\n".join(
        f"## Site {label}\n\n{filler}{words}."
        for label, words in (("A", question), ("B", "habitat"), ("C", "survey"))
    )
    doc = page(URL, text=content)
    assert "Passages for" in render_document(doc, query=question)
    with paginating(URL, ScrapeOptions(mode="full")):
        reply = render_document(doc, query=question)
    assert "Showing the whole document" in reply
    assert "The full view was requested." in reply
    assert "No passage matched" not in reply


def test_budget_that_excludes_a_match_is_named_on_the_word_count_line() -> None:
    paragraphs = [
        f"## Station {i}\n\nThe regulator serves workbench {i} during the afternoon shift."
        for i in range(550)
    ]
    doc = page(URL, text="\n\n".join(paragraphs))
    for limit in (None, 310, 30_000):
        reply = (
            render_document(doc, query="regulator")
            if limit is None
            else render_document(doc, limit, query="regulator")
        )
        status = next(line for line in reply.splitlines() if line.startswith("Passages for"))
        assert (
            "showing about" in status and f"Passage budget {limit or 4600:,} characters" in status
        )
