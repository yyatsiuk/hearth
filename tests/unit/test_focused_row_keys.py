"""A row is kept by the key a question names in any of its cells, every such row."""

from hearth.answers.passages.select import select

_COMPANIES = (
    ("JQVN", "Jaqven Technology", "Information Technology"),
    ("VQVL", "Veqval Systems", "Health Care"),
    ("NQDV", "NiqDov", "Information Technology"),
    ("OZQA", "Ozqa, Inc.", "Information Technology"),
    ("CQZN", "Cazquin", "Industrials"),
    ("JQ", "Kelquor", "Consumer Staples"),
    ("QZ", "Quill Zindle", "Consumer Staples"),
)


def _index_page() -> str:
    filler = [(f"T{n:03d}", f"Company {n} Holdings", "Financials") for n in range(600)]
    rows = sorted([*filler, *_COMPANIES])
    body = "\n".join(
        f"| [{s}](https://example.com/{s}) | [{n}](https://example.com/w/{n}) | {g} |"
        for s, n, g in rows
    )
    return (
        "# List of Zemra 500 companies\n\n## Components\n\n| Symbol | Security | Index Sector |\n"
        f"| --- | --- | --- |\n{body}\n\n## Changes\n\n" + "Index changes are announced. " * 40
    )


def test_every_row_a_question_names_by_symbol_or_by_name_is_kept() -> None:
    # The query uses both symbols and names. Three rows match only in the second column,
    # and one requested company has no row.
    query = "Jaqven JQVN Veqval VQVL NiqDov NQDV Ozqa VindleDB Cazquin Kelquor Quill Zindle"
    excerpt = select(_index_page(), query, 30_000)
    for symbol, _, _ in _COMPANIES:
        assert f"| [{symbol}](" in excerpt.text
    assert "Company 1 Holdings" not in excerpt.text and '"VindleDB"' in excerpt.absent
    # Named by name alone, as a reader would.
    excerpt = select(_index_page(), "Veqval Cazquin Kelquor Quill Zindle NiqDov", 30_000)
    assert all(f"[{name}]" in excerpt.text for name in ("Veqval Systems", "Cazquin", "Kelquor"))
    assert "[Quill Zindle]" in excerpt.text and "[NiqDov]" in excerpt.text


def test_a_value_most_rows_share_is_not_a_key() -> None:
    # Many towns share the same county, so the county alone cannot identify a row.
    rows = "\n".join(f"| No | Wexmere | Town {n} | {4800 + n} | .0875 |" for n in range(40))
    page = (
        "# Rates\n\n| Rate change | County | Location | Code | Rate |\n"
        f"| --- | --- | --- | --- | --- |\n{rows}\n\n## Notes\n\n" + "Rates change quarterly. " * 60
    )
    text = select(page, "Town 7 Wexmere County rate", 3000).text
    assert "| Town 7 |" in text and "| Town 8 |" not in text


def test_an_answer_row_under_a_question_header_is_kept_by_its_date() -> None:
    # The first question is the table header. Its answer starts in the second cell
    # of the first body row.
    answers = "\n".join(
        f"| **{n}\\.** | **Question {n} about the minimum wage per hour?** |\n"
        f"|  | Answer {n}: " + "employers must pay the minimum wage per hour. " * 8 + "|"
        for n in range(2, 12)
    )
    page = (
        "# Minimum Wage FAQ\n\n| **1\\.** | **What is the minimum wage in Velmora?** |\n"
        "| --- | --- |\n|  | Effective January 1, 2026, the minimum wage is $16.90 per hour "
        f"for all employers. |\n{answers}\n\nDecember 2025"
    )
    excerpt = select(page, "effective January 1 2026 minimum wage per hour", 30_000)
    assert "$16.90 per hour" in excerpt.text and "Answer 5" not in excerpt.text
    assert len(excerpt.text) < 1000
