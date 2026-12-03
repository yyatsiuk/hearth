"""A numbered provision owns its text even when the rest of the page cites it."""

# ruff: noqa: RUF001 -- compatibility characters are the test inputs

import pytest

from hearth.answers.passages.select import select
from hearth.answers.passages.statute import provision
from hearth.engine.snapshot.model import Node
from hearth.engine.table_query import Columns, Query
from hearth.output.sections import find, sections
from tests.unit.engine.test_story_lists import n, read


@pytest.mark.parametrize("query", ["Section 9", "s. 9", "§ ９", "Art. 9", "Article 9", "9"])
def test_number_selects_the_provision_past_version_links(query: str) -> None:
    page = (
        "# Changes over time for: Section 9\n\nEarlier dates.\n\n"
        "##### 9Quality\n\n(1) First.\n\n(2) Last."
    )
    result = select(page, query, 1000)
    assert result.matched and not result.absent
    assert result.text == page[page.index("#####") :]


def test_marked_paragraphs_become_addressable_headings_and_bound_the_passage() -> None:
    def caption(label: str, title: str) -> Node:
        return n("p", "", n("b", label, n("br"), n("span", title)))

    page = read(
        caption("Book 1", "Obligations"),
        caption("Title 3", "Remedies"),
        caption("Section 82a", "Compensation"),
        n("p", "(1) Payment is due."),
        n("p", "(2) Interest accrues."),
        caption("Section 83", "Time limits"),
        n("p", "Section 82a applies in the same way."),
        n("p", "Section 84 requires written notice."),
        n("p", "", n("a", "Section 85", href="/elsewhere")),
        meta=None,
    )
    tree = sections(page)
    assert [s.title for s in tree] == [
        "Book 1 Obligations",
        "Title 3 Remedies",
        "Section 82a Compensation",
        "Section 83 Time limits",
    ]
    assert tree[2].path == tuple(s.title for s in tree[:3])
    result = select(page, "Section 82a", 1000)
    assert result.text.splitlines() == [
        "###### Section 82a Compensation",
        "",
        "(1) Payment is due.",
        "",
        "(2) Interest accrues.",
    ]


def test_dense_provision_keeps_its_adjacent_heading() -> None:
    page = read(
        n("div", "", n("h1", "Local levy", n("br"), n("span", "§ 19 Relief"))),
        n("div", "", n("p", "(1) " + "Provision text. " * 100), n("p", "(2) Last.")),
        meta=None,
    )
    assert page.startswith("# Local levy § 19 Relief")
    assert select(page, "§ 19", 4000).text.endswith("(2) Last.")


def test_fitting_unmatched_page_keeps_the_notice_and_last_paragraph() -> None:
    page = "First paragraph. " * 110 + "\n\nLast paragraph."
    result = select(page, "absent", len(page))
    assert not result.matched and "does not contain" in result.absent
    assert result.text == page


@pytest.mark.parametrize(
    ("q", "heading"), [("Regulation 30", "Regulation 30"), ("第709条", "第７０９条")]
)
def test_explicit_numbers_do_not_select_a_longer_identifier(q: str, heading: str) -> None:
    page = (
        f"# Index\n\nSee {q}.\n\n## {heading} Compensation\n\nPayment."
        "\n\n## Regulation 301\n\nOther."
    )
    assert select(page, q, 1000).text == f"## {heading} Compensation\n\nPayment."


def test_width_is_for_matching_only_in_a_passage_heading_and_notice() -> None:
    page = "# Log\n\n## 令和８年度\n\n令和８年４月\n\n令和８年９月\n\n## 令和７年度\n\nLast year."
    result = select(page, "令和8年", 1000)
    assert result.matched and not result.absent and "令和８年９月" in result.text
    target = find(sections(page), "令和8年度")
    assert target and target.title == "令和８年度"


def test_bare_number_needs_a_single_provision_and_a_reference_in_prose_is_not_a_title() -> None:
    page = "## Article 9 Scope\n\nFirst.\n\n## Article 10 Rates\n\nSee Article 9."
    assert provision(page, "9", 200) is None
    assert provision("## Changes for: § 9\n\nNo.\n\n```\n# § 9\n```", "§ 9", 200) is None


def test_compatibility_collisions_keep_source_spelling_and_ordinal_syntax() -> None:
    page = "# ﬁle Ⅳ\n\nUnits in m².\n\n# ²\n\nExponent.\n\n# End"
    target = find(sections(page), "file IV")
    assert target and target.title == "ﬁle Ⅳ"
    result = select(page, "m2", 1000)
    assert result.matched and not result.absent and "m²" in result.text
    for label in ("Example™", "Example℠"):
        match = select(f"# Products\n\n{label} costs five dollars.", "Example", 1000)
        assert match.matched and not match.absent and label in match.text
    # A superscript is a printed title. Only a decimal selector is an outline ordinal.
    target = find(sections("# Other\n\n# Middle\n\n# ²"), "²")
    assert target and target.number == 3


def test_compatibility_matching_in_table_rows_keeps_the_printed_cell() -> None:
    query = Query.parse("ID 10, Town East")
    columns = Columns.infer(["ＩＤ", "Town"], ["９", "North"], query)
    assert (
        columns.match(["１０", "Ｅａｓｔ"], query).rank > columns.match(["９", "North"], query).rank
    )
    table = "| Name | Value |\n| --- | --- |\n| ＡＢ－１０ | wide row |\n| AB-11 | other row |"
    result = select(table, "AB-10 value", 500)
    assert not result.absent and "ＡＢ－１０" in result.text and "other row" not in result.text


def test_repealed_range_and_subchapter_keep_their_logical_parent() -> None:
    page = (
        "##### Chapter 2 Rent\n\n##### Subchapter 1 Terms\n\n###### Sections 3 to 6 (repealed)"
        "\n\n###### Section 7 Notice\n\n(1) Last.\n\n##### Chapter 3 Sale"
    )
    chapter, subchapter, repealed, notice, sale = sections(page)
    assert chapter.end == subchapter.end == sale.start
    assert notice.path == (chapter.title, subchapter.title, notice.title)
    assert select(page, "Section 4", 1000).text == "###### " + repealed.title


def test_unnumbered_prose_and_navigation_within_a_provision() -> None:
    body = (
        "## 9goods\n\nGoods shall conform.\n\n- [Previous](a)\n\n- [Next](b)\n\n(2) Also applies."
    )
    page = f"## Section 9 versions\n\nChoose a date.\n\n{body}\n\n# Contact\n\nFooter."
    for query in ("9", "Section 9"):
        assert select(page, query, 1000).text == body


def test_regulation_number_printed_in_first_clause_below_its_caption() -> None:
    body = (
        "# Crossing Regulations\n\n### Opening hours\n\n"
        + r"19\.—(1) Open at dawn."
        + "\n\n(2) Gates close at sunset."
    )
    page = body + "\n\n## Edition notes\n\nConsult the earlier edition."
    assert select(page, "Regulation 19", 2000).text == body
    assert provision(page, "Regulation 1", 2000) is None
    assert (
        provision(page.replace("Crossing Regulations", "Quotations"), "Regulation 19", 2000) is None
    )
