"""A row is kept by the key a question names in any of its cells, every such row."""

from hearth.passages import select

_COMPANIES = (
    ("MRVL", "Marvell Technology", "Information Technology"),
    ("VEEV", "Veeva Systems", "Health Care"),
    ("NTAP", "NetApp", "Information Technology"),
    ("OKTA", "Okta, Inc.", "Information Technology"),
    ("CPRT", "Copart", "Industrials"),
    ("KR", "Kroger", "Consumer Staples"),
    ("DG", "Dollar General", "Consumer Staples"),
)


def _sp500() -> str:
    filler = [(f"T{n:03d}", f"Company {n} Holdings", "Financials") for n in range(600)]
    rows = sorted([*filler, *_COMPANIES])
    body = "\n".join(
        f"| [{s}](https://example.com/{s}) | [{n}](https://example.com/w/{n}) | {g} |"
        for s, n, g in rows
    )
    return (
        "# List of S&P 500 companies\n\n## Components\n\n| Symbol | Security | GICS Sector |\n"
        f"| --- | --- | --- |\n{body}\n\n## Changes\n\n" + "Index changes are announced. " * 40
    )


def test_every_row_a_question_names_by_symbol_or_by_name_is_kept() -> None:
    # en.wikipedia.org S&P 500 list, 2026-11-26: a question naming eight companies got
    # the four whose ticker it also named; Copart, Kroger and Dollar General were named
    # only by their names, in the table's second column.
    query = "[private text removed]"
    excerpt = select(_sp500(), query, 30_000)
    for symbol, _, _ in _COMPANIES:
        assert f"| [{symbol}](" in excerpt.text
    assert "Company 1 Holdings" not in excerpt.text and '"MongoDB"' in excerpt.absent
    # Named by name alone, as a reader would.
    excerpt = select(_sp500(), "Veeva Copart Kroger Dollar General NetApp", 30_000)
    assert all(f"[{name}]" in excerpt.text for name in ("Veeva Systems", "Copart", "Kroger"))
    assert "[Dollar General]" in excerpt.text and "[NetApp]" in excerpt.text


def test_a_value_most_rows_share_is_not_a_key() -> None:
    # dor.wa.gov: "King" is the county of dozens of rows; it names none of them.
    rows = "\n".join(f"| No | King | Town {n} | {1800 + n} | .1050 |" for n in range(40))
    page = (
        "# Rates\n\n| Rate change | County | Location | Code | Rate |\n"
        f"| --- | --- | --- | --- | --- |\n{rows}\n\n## Notes\n\n" + "Rates change quarterly. " * 60
    )
    text = select(page, "Town 7 King County rate", 3000).text
    assert "| Town 7 |" in text and "| Town 8 |" not in text


def test_an_answer_row_under_a_question_header_is_kept_by_its_date() -> None:
    # dir.ca.gov minimum wage FAQ, 2026-11-26: the first question is the table's header
    # row and its answer the first body row, with an empty first cell, which was dropped.
    answers = "\n".join(
        f"| **{n}\\.** | **Question {n} about the minimum wage per hour?** |\n"
        f"|  | Answer {n}: " + "employers must pay the minimum wage per hour. " * 8 + "|"
        for n in range(2, 12)
    )
    page = (
        "# Minimum Wage FAQ\n\n| **1\\.** | **What is the minimum wage in California?** |\n"
        "| --- | --- |\n|  | Effective January 1, 2026, the minimum wage is $16.90 per hour "
        f"for all employers. |\n{answers}\n\nDecember 2025"
    )
    excerpt = select(page, "[private text removed]", 30_000)
    assert "$16.90 per hour" in excerpt.text and "Answer 5" not in excerpt.text
    assert len(excerpt.text) < 1000
