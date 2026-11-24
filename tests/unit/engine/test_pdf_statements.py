"""Statement tables are reconstructed from the printed periods and figure positions."""

from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_open_tables import _read, _row


def test_right_aligned_period_groups_keep_the_caption_and_section_rows() -> None:
    pdf = PdfBuilder().page()
    pdf.text(60, 65, "Statement of operations", size=18)
    _row(pdf, 82, (60, "(in millions)"))
    _row(pdf, 109, (245, "Three Months Ended"), (445, "Year Ended"))
    _row(pdf, 121, (287, "December 31"), (432, "December 31"))
    _row(pdf, 137, (244, "2024"), (326, "2025"), (389, "2024"), (471, "2025"))
    _row(
        pdf,
        153,
        (60, "Revenue"),
        (232, "$2,480"),
        (314, "$2,778"),
        (372, "$11,102"),
        (454, "$12,241"),
    )
    _row(pdf, 171, (60, "Expenses:"))
    _row(pdf, 189, (68, "Services (1)"), (250, "27"), (330, "(38)"), (395, "42"), (488, "-"))
    _row(pdf, 207, (68, "Margin"), (243, "12%"), (325, "14%"), (388, "15%"), (470, "16%"))

    md = _read(pdf)
    assert "(in millions)" in md
    assert (
        "|  | Three Months Ended December 31 / 2024 | Three Months Ended December 31 / 2025 "
        "| Year Ended December 31 / 2024 | Year Ended December 31 / 2025 |"
    ) in md
    assert "| Revenue | $2,480 | $2,778 | $11,102 | $12,241 |" in md
    assert "| Expenses: |  |  |  |  |\n| Services (1) | 27 | (38) | 42 | - |" in md
    assert "| Margin | 12% | 14% | 15% | 16% |" in md


def test_date_columns_keep_detached_currency_and_vertically_centered_values() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 75, (60, "(in millions)"), (278, "January 31, 2024"), (421, "January 31, 2025"))
    _row(pdf, 93, (60, "Assets"))
    _row(pdf, 111, (60, "Cash"), (280, "$"), (333, "1,700"), (423, "$"), (476, "1,890"))
    _row(pdf, 124, (60, "Long-term and"))
    _row(pdf, 129, (341, "125"), (484, "404"))
    _row(pdf, 134, (60, "short-term deposits"))
    _row(pdf, 148, (60, "Securities"), (338, "1 500"), (484, "480"))

    md = _read(pdf)
    assert "(in millions)\n\n|  | January 31, 2024 | January 31, 2025 |" in md
    assert "| Cash | $ 1,700 | $ 1,890 |" in md
    assert "| Long-term and short-term deposits | 125 | 404 |" in md
    assert "| Securities | 1 500 | 480 |" in md


def test_gutter_value_leaves_the_whole_statement_as_paragraphs() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 75, (278, "January 31, 2024"), (421, "January 31, 2025"))
    _row(pdf, 93, (60, "Cash"), (333, "1,700"), (476, "1,890"))
    _row(pdf, 111, (60, "Inventory"), (388, "404"))
    _row(pdf, 129, (60, "Securities"), (335, "1,500"), (484, "480"))

    md = _read(pdf)
    assert "| ---" not in md
    assert "Inventory" in md and "404" in md and "1,700" in md


def test_currency_column_and_units_on_the_year_line_stay_with_the_statement() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 78, (339, "Year Ended January 31"))
    _row(pdf, 94, (60, "(in thousands)"), (310, "2024"), (430, "2025"))
    _row(pdf, 112, (60, "Income"), (270, "$"), (314, "100"), (390, "$"), (434, "200"))
    _row(pdf, 130, (60, "Expenses"), (314, "250"), (434, "310"))
    _row(pdf, 148, (60, "Margin"), (312, "(15%)"), (432, "(12%)"))

    md = _read(pdf)
    assert (
        "(in thousands)\n\n|  | Year Ended January 31 / 2024 | Year Ended January 31 / 2025 |" in md
    )
    assert "| Income | $ 100 | $ 200 |" in md


def test_crossing_period_groups_leave_the_statement_as_paragraphs() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 82, (188, "Three Months Ended"), (492, "Year Ended"))
    _row(pdf, 94, (287, "November 30"), (488, "December 31"))
    _row(pdf, 110, (170, "2024"), (260, "2025"), (325, "2023"), (420, "2024"), (518, "2025"))
    for y, label, first in [(128, "Sales", 21), (146, "Expenses", 31), (164, "Income", 41)]:
        _row(
            pdf,
            y,
            (60, label),
            *((x + 11, str(first + i)) for i, x in enumerate((170, 260, 325, 420, 518))),
        )
    md = _read(pdf)
    assert "| ---" not in md
    assert "Sales 21 22 23 24 25" in md


def test_left_aligned_wrap_can_straddle_a_labeled_value_row() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 72, (278, "January 31, 2024"), (421, "January 31, 2025"))
    _row(pdf, 92, (60, "Equity"))
    _row(pdf, 113, (60, "Share capital authorized and"))
    _row(pdf, 127, (60, "issued, net of repurchased"), (333, "1,700"), (476, "1,890"))
    _row(pdf, 141, (60, "shares as at the balance date"))
    _row(pdf, 159, (60, "Net assets"), (335, "1,500"), (478, "1,480"))

    md = _read(pdf)
    assert "| Equity |  |  |" in md
    assert (
        "| Share capital authorized and issued, net of repurchased shares as at the balance date "
        "| 1,700 | 1,890 |"
    ) in md
