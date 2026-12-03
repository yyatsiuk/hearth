"""Article identifiers are compared in their printed context; quotations are prose."""

# ruff: noqa: RUF001 -- full-width digits are inputs to the matcher

import pytest

from hearth.answers.passages.select import select
from hearth.answers.passages.statute import provision


@pytest.mark.parametrize(
    ("query", "heading"),
    [
        ("Art. １４", "Artículo 14"),
        ("Artikel 14", "Art 14"),
        ("art. XIV", "Artikel 14"),
        ("Article 14", "Article. XIV."),
        ("第14条", "第十四条"),
        ("第十四条", "第１４条"),
    ],
)
def test_equivalent_article_heading_owns_whole_provision(query: str, heading: str) -> None:
    text = f"## {heading}\n\nAn opening clause.\n\n(2) Its condition."
    page = f"## Background\n\nSee {query}.\n\n{text}\n\n## Art 141\n\nOther."
    assert select(page, query, 300).text == text


@pytest.mark.parametrize(
    ("label", "next_label", "query"),
    [
        ("**第二十三条**", "**第二十四条**", "第２３条"),
        ("Article XXIII", "Article XXIV", "art. 23"),
    ],
)
def test_plain_article_run_is_bounded_and_skips_fenced_labels(
    label: str, next_label: str, query: str
) -> None:
    text = f"{label}\n\nThe first clause.\n\nThe last clause."
    page = f"# Charter\n\n```\n{label}\n```\n\n{text}\n\n{next_label}\n\nNext."
    assert select(page, query, 300).text == text


def test_malformed_numerals_and_citations_are_not_article_labels() -> None:
    page = "## Article IIII\n\nWrong.\n\nArticle IV describes the procedure."
    assert provision(page, "Article 4", 300) is None
    assert provision("## 第十十条\n\nWrong.", "第20条", 300) is None


def test_derivative_article_is_distinct_and_bounds_its_parent() -> None:
    assert provision("## 第12条の2\n\nOther.", "第十二条", 300) is None
    page = "第十二条\n\nParent.\n\n第十二条の二\n\nChild.\n\n第十三条\n\nNext."
    assert select(page, "Article 12", 300).text == "第十二条\n\nParent."
    assert (
        provision("第十二条 を参照してください。\n\n第十三条\n\nNext.", "Article 12", 300) is None
    )


def test_mixed_heading_levels_and_label_punctuation() -> None:
    body = "## Artículo 7: Reglas\n\nAn opening clause.\n\n### Conditions\n\nA closing clause."
    assert select(body + "\n\nArtículo 8\n\nNext.", "Article 7", 300).text == body
    plain = "Article VII\n\nOne.\n\n### Conditions\n\nTwo."
    assert select(plain + "\n\nArticle VIII\n\nNext.", "Article 7", 300).text == plain
