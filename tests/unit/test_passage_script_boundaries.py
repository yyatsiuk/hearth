"""Passage choice and missing-word notices agree at a change of script."""

import pytest

from hearth.answers.evidence.compose import render as render_evidence
from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.literal import absent_terms, asked_terms, literal_blocks
from hearth.answers.passages.ranking import lexical_matcher, rank
from hearth.answers.passages.select import select
from hearth.models import ScrapeOptions, SearchResponse, SearchResult
from hearth.output.document import render_document
from hearth.reading.continuation import paginating
from tests.support.fake_engine import page


@pytest.mark.parametrize(
    ("term", "printed"),
    [
        ("1,280", "1,280円"),
        ("1280", "共计1,280元"),
        ("2026", "于2026年"),
        ("12", "12月"),
        ("3", "第3日"),
        ("48", "48人"),
        ("32", "32件"),
        ("1,280", "1,280원"),
        ("58", "총58개"),
        ("Python", "Python入門"),
        ("Python", "カナPythonかな"),
        ("Python", "한Python글"),
        ("Vue.js", "Vue.js入門"),
    ],
)
def test_term_between_scripts_selects_its_printed_passage(term: str, printed: str) -> None:
    page = "# Register\n\n" + "Unrelated line. " * 30 + f"\n\n{printed}"
    excerpt = select(page, term, 120)
    assert excerpt.matched and printed in excerpt.text and not excerpt.absent
    assert absent_terms(page, asked_terms(term)) == ()
    assert literal_blocks(blocks(printed, 120), (term,)) == (0,)
    assert lexical_matcher(term)(printed).terms


@pytest.mark.parametrize(
    ("term", "near"),
    [
        ("cat", "category入門"),
        ("1,280", "価格21,280円"),
        ("1,280", "価格1,2805円"),
        ("1,280", "価格1,280.5円"),
        ("1,280", "価格1280.5kg"),
    ],
)
def test_script_boundary_does_not_shorten_a_word_or_amount(term: str, near: str) -> None:
    assert not lexical_matcher(term)(near).terms
    assert not literal_blocks(blocks(near, 200), (term,))
    assert absent_terms(near, asked_terms(term)) == (term,)
    assert not select(near, term, 200).matched


def test_quoted_phrase_at_script_boundary_outranks_its_component_words() -> None:
    page = blocks("Learn a language.\n\n学Learn Python入門", 300)
    _, evidence = rank(page, '"Learn Python"', 300, {}, phrases=True)
    assert evidence.body == [frozenset(), frozenset({'"learn python"'})]


def test_cjk_word_still_matches_only_a_contiguous_run() -> None:
    match = lexical_matcher("時間帯")
    assert match("標準時間帯別").terms == {"時間帯"}
    assert not match("時間と帯").terms


def test_a_latin_word_keeps_its_boundaries_next_to_another_script_with_spaces() -> None:
    page = "A register lists жPython and Pythonβ."
    assert not lexical_matcher("Python")(page).terms
    result = select(page, "Python", 200)
    assert not result.matched and not result.absent and result.text == page


def test_amount_with_attached_unit_keeps_its_meaning_on_an_english_page() -> None:
    result = select("The fee is 1,280.", "1,280円", 200)
    assert not result.matched and result.absent.endswith('does not contain "280円".')


def test_mixed_amount_keeps_its_literal_spelling_beside_another_number() -> None:
    match = lexical_matcher("1.20元 1,280")
    assert match("1.20元 / 1,280円").terms == {"1.20元", "1280"}
    assert match("120元 / 1,280円").terms == {"1280"}
    assert lexical_matcher("3")("room 3").terms == frozenset()


@pytest.mark.parametrize(("query", "title"), [("Python", "Python入門"), ("1280", "税額1,280円")])
def test_term_in_a_section_heading_selects_the_prose_below_it(query: str, title: str) -> None:
    page = (
        "# Book\n\n## History\n\n"
        + "Background information. " * 30
        + f"\n\n## {title}\n\nOpen the console.\n\n## Other topics\n\n"
        + "A different subject. " * 30
    )
    result = select(page, query, 170)
    assert result.matched and "Open the console." in result.text and not result.absent


def test_amount_lookup_keeps_a_second_literal_in_its_printed_spelling() -> None:
    line = "[Image: 1.20元]"
    terms = ("1.20元", "1,280")
    assert literal_blocks(blocks(line, 200), terms) == (0,)
    assert line in select(line, " ".join(terms), 200).text


def test_quoting_an_amount_does_not_match_a_longer_decimal() -> None:
    match = lexical_matcher('"1,280"')
    assert match("1,280円").terms
    assert not match("1,280.5円").terms
    assert not select("1,280.5円", '"1,280"', 200).matched
    assert not lexical_matcher('"280"')("価格1 280円").terms


def test_complete_amount_identifies_the_heading_among_similar_amounts() -> None:
    page = (
        "# Book\n\n## History\n\n"
        + "Background information. " * 30
        + "\n\n## 税額21,280円\n\nOther fee.\n\n## 税額1,280円\n\nThe requested fee."
    )
    result = select(page, "1,280", 120)
    assert (
        result.matched and "The requested fee." in result.text and "Other fee." not in result.text
    )


def test_focused_read_and_evidence_quote_the_same_amount() -> None:
    query = "1,280"
    line = "The charge is 1,280円."
    doc = page(
        "https://example.org/register", text="Spare details. " * 90 + "\n\n## Fees\n\n" + line
    )
    results = SearchResponse(query=query, results=(SearchResult(url=doc.url, title="Register"),))
    focused = render_document(doc, 300, query=query)
    evidence = render_evidence(results, (doc,), query, 1000)
    assert (
        line in focused and "Nothing matched" not in focused and "does not contain" not in focused
    )
    assert line in evidence and "No passage shown" not in evidence


def test_space_grouped_amount_is_read_from_its_first_digit() -> None:
    text = "合計1 280 999 units"
    for query, present in [("1,280,999", True), ("280,999", False), ("999", False)]:
        assert bool(lexical_matcher(query)(text).terms) == present
        assert bool(literal_blocks(blocks(text, 200), (query,))) == present
        assert (not absent_terms(text, asked_terms(query))) == present


def test_larger_fenced_amount_cannot_require_the_wrong_passage() -> None:
    text = (
        "# Rates\n\n## Reference\n\n```\n" + "Different rate.\n\n" * 20 + "合計1,280,000円\n```"
        "\n\n## Actual fee\n\nThe fee is 1,280円.\n\n## Other\n\n" + "More text. " * 60
    )
    result = select(text, "1,280", 115)
    assert (
        result.matched and "The fee is 1,280円." in result.text and "1,280,000" not in result.text
    )


@pytest.mark.parametrize("amount", ["2,640円", "2,640만", "1,102,640원"])
def test_amount_with_unit_ranks_only_the_complete_printed_amount(amount: str) -> None:
    lead, _, tail = amount.partition(",")
    assert asked_terms(amount).terms == (amount,)
    hit = lexical_matcher(amount)
    assert hit(f"合計{amount}입니다").terms == {amount}
    for other in (f"{lead}月", tail, amount[-1], f"3{amount}", f"9,{amount}"):
        assert not hit(other).terms
        assert not select(other, amount, 500).matched


def test_grouped_price_keeps_the_matching_passage_when_the_page_fits() -> None:
    markdown = (
        "## Handling\n\nOther fees are listed in 円 for 2日.\n\n"
        "## Registration\n\nThe charge is 2,640円 per entry.\n\n"
        "## Schedule\n\nUnrelated session details."
    )
    result = select(markdown, "2,640円", 30_000)
    assert result.matched and "The charge is 2,640円" in result.text
    assert "Other fees" not in result.text and "Unrelated session" not in result.text
    with paginating("https://example.org/fees", ScrapeOptions(mode="full")):
        assert select(markdown, "2,640円", 30_000).text == markdown


def test_compound_date_remains_one_printed_run() -> None:
    match = lexical_matcher("12年3月")
    assert match("第12年3月").terms == {"12年3月"}
    assert not match("第12年6月").terms


def test_a_space_group_is_not_a_separate_price() -> None:
    for text, found in [("合計1 280円", False), ("2026 280円", True)]:
        for query in ("280円", '"280円"'):
            assert bool(lexical_matcher(query)(text).terms) == found
            assert select(text, query, 400).matched == found
