"""Period labels alone do not establish field-pair evidence."""

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.select import select
from hearth.answers.passages.tables import focus


def test_period_headings_do_not_mask_the_following_financial_value() -> None:
    source = (
        "## Statement of operations (in millions)\n\n"
        "Three Months Ended\n\nYear Ended December 31\n\nDecember 31\n\n"
        "2024 2025 2024 2025\n\nRevenue $1,900 $2,100 $7,200 $8,400\n\n"
        + "Other information. "
        * 400
    )
    query = "full-year 2025 revenue total revenue year ended December 31, 2025"

    assert not focus(blocks(source, 450), query, 450)
    assert "$8,400" in select(source, query, 450).text
