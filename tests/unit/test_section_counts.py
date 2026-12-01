"""The word counts of a section reply describe the words shown, not the whole page."""

import re

from hearth.engine.content import passage_word_counts, word_count
from hearth.output import render_document
from tests.support.fake_engine import page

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
    shown, total, body = counts(render_document(doc, query="flash size", section="Usage"))
    assert abs(shown - body) <= body * 0.05
    assert abs(total - body) <= body * 0.05


def test_a_section_cut_short_counts_its_own_total() -> None:
    doc = page(URL, text=guide(500, 900))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1900})})
    shown, total, body = counts(render_document(doc, 1500, query="flash size", section="Usage"))
    assert shown < total
    assert abs(shown - body) <= body * 0.05
    assert 880 <= total <= 960


def test_a_partial_page_uses_the_markdown_total() -> None:
    doc = page(URL, text=guide(500, 900))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1000})})
    text = render_document(doc, 1500, query="flash size")
    assert counts(text)[1] == word_count(doc.markdown)
    assert " · showing about " in text


def test_shown_count_comes_from_the_quoted_body_after_image_filtering() -> None:
    markdown = "## 안내\n\n[[Image: 지도 미리보기]](https://example.com/map)\n\n- 주소: 광장 앞"
    doc = page(URL, text=markdown)
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 434})})
    reply = render_document(doc, query="주소")
    body = BODY.search(reply)
    assert body and "광장 앞" in body[2] and "Image:" not in body[2]
    assert counts(reply)[:2] == (word_count(body[2]), word_count(markdown))
    header = next(line for line in reply.splitlines() if line.startswith("Passages for"))
    assert header.endswith(f"showing about {word_count(body[2])} of {word_count(markdown)} words.")


def test_all_the_markdown_has_an_exact_count_even_when_reader_stats_differ() -> None:
    markdown = "## Guide\n\nRead the guide."
    doc = page(URL, text=markdown)
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 2})})
    reply = render_document(doc, query="guide")
    assert "showing 5 of 5 words." in reply
    assert "5 words" in next(line for line in reply.splitlines() if line.startswith("Status:"))


def test_repeated_heading_words_do_not_count_as_extra_source_occurrences() -> None:
    source = "## 表\n\nred 18\n\nblue 20\n\ngreen 31"
    quoted = "## 表\n\nred 18\n\n## 表\n\nblue 20"
    assert passage_word_counts(source, quoted) == (6, 8)


def test_complete_cjk_table_uses_exact_wording() -> None:
    markdown = "# Rates\n\n| City | Cost |\n| --- | --- |\n| 北京 | $21 |"
    reply = render_document(page(URL, text=markdown), 3000, query="Cost for 北京")
    assert markdown in reply and "showing 18 of 18 words." in reply


def test_table_header_repeated_across_a_gap_cannot_borrow_words_from_omitted_rows() -> None:
    rows = "\n".join(f"| k{i} | line omitted |" for i in range(16))
    markdown = (
        "## Values\n\n| Key | Value |\n| --- | --- |\n| alpha | singular first |\n"
        f"{rows}\n| omega | singular final |\n\n## Other\n\nWords Key Value Values and so on."
    )
    reply = render_document(page(URL, text=markdown), 200, query="singular")
    assert reply.count("| Key | Value |") == 2
    assert "showing about 24 of 129 words." in reply
