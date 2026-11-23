"""The same source rows should answer query scrape and URL-directed evidence."""

import io
from datetime import UTC, datetime

import pytest
import xlsxwriter

from hearth.engine.adapters.common import html_markdown
from hearth.engine.office import xlsx_markdown
from hearth.evidence import render
from hearth.models import Document, SearchResponse, SearchResult
from hearth.passages import select

URL = "https://example.com/schedule"


def replies(markdown: str, question: str) -> tuple[str, str]:
    doc = Document(
        url=URL,
        final_url=URL,
        title="Schedule",
        markdown=markdown,
        tier="direct",
        status="ok",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    search = SearchResponse(query=question, results=(SearchResult(url=URL, title=doc.title),))
    return select(markdown, question, 30_000).text, render(search, (doc,), question, 4000)


@pytest.mark.parametrize("rowspan", [False, True])
def test_html_row_label_beats_mentions_and_keeps_its_continuation(rowspan: bool) -> None:
    label = '<td rowspan="2">Standard Renewal</td>' if rowspan else "<td>Standard Renewal</td>"
    empty = "" if rowspan else "<td></td>"
    page = html_markdown(
        "<h2>Processing charges</h2><table>"
        "<tr><th>Service</th><th>Condition</th><th>Price</th></tr>"
        "<tr><td>Express</td><td>May use the Standard Renewal option for any "
        "Standard Renewal application.</td><td>$96</td></tr>"
        f"<tr>{label}<td>Paper</td><td>$21</td></tr>"
        f"<tr>{empty}<td>Online</td><td>$18</td></tr>"
        "<tr><td>Duplicate</td><td>Same-day</td><td>$8</td></tr></table>",
        URL,
    )
    for reply in replies(page, "What does Standard Renewal cost?"):
        assert "Processing charges" in reply and "| Service | Condition | Price |" in reply
        assert "$21" in reply and "$18" in reply
        assert "$96" not in reply and "Duplicate" not in reply


def test_pdf_form_label_stays_with_its_values_and_page_header() -> None:
    page = """# Fee schedule

<!-- page 12 -->

## X-100

Form and Purpose Filing Charges

| Form | Filing Purpose | Charges |
| --- | --- | --- |
| X-100 Report | When filed with X-200 for general filing | $700 |

General filing for an adult applicant.

X-200 Application for Permanent Membership for an applicant over the age of 18

Paper Filing: $540

Online Filing: $420

<!-- page 13 -->

| Form | Filing Purpose | Charges |
| --- | --- | --- |
| X-300 Waiver | X-200 applicant over the age of 18 | $110 |
"""
    for reply in replies(page, "X-200 filing fee applicant over age 18"):
        assert "X-200 Application for Permanent Membership" in reply
        assert "Paper Filing: $540\n\nOnline Filing: $420" in reply
        assert "Fee schedule" in reply and "| Form | Filing Purpose | Charges |" in reply
        assert "$110" not in reply and "$700" not in reply and "## X-100" not in reply


def test_workbook_row_keeps_later_header_lines() -> None:
    content = io.BytesIO()
    with xlsxwriter.Workbook(content) as workbook:
        sheet = workbook.add_worksheet("Annual estimates")
        for i, row in enumerate(
            [
                ["Annual estimates"],
                ["Region", "Population estimate", None],
                [None, 2023, 2024],
                ["Lakeside", 1251, 1351],
                ["Lakeside Heights", 8886, 9896],
                ["Forest", 15, 22],
            ]
        ):
            sheet.write_row(i, 0, row)
    page = xlsx_markdown(content.getvalue())
    for reply in replies(page, "What was the 2024 population estimate for Lakeside?"):
        assert "Sheet: Annual estimates" in reply
        assert "Region" in reply and "Population estimate" in reply and "2024" in reply
        assert "Lakeside" in reply and "1351" in reply
        assert "9896" not in reply and "Forest" not in reply


@pytest.mark.parametrize("question", ["Which vaccine doses are listed at 15 months?", "Age 15 mos"])
def test_age_column_only_keeps_populated_cells_and_their_labels(question: str) -> None:
    page = """## Birth to 15 Months

| Vaccine | 12 mos | 15 mos |
| --- | --- | --- |
| A | 2nd dose | 3rd dose |
| B | 4th dose | |
| C | | 1st dose |

## 18 Months to 18 Years

| Vaccine | 18 mos |
| --- | --- |
| D | 4th dose |
"""
    for reply in replies(page, question):
        assert "| Vaccine | 15 mos |" in reply
        assert "| A | 3rd dose |" in reply and "| C | 1st dose |" in reply
        assert "| B |" not in reply and "| D |" not in reply


def test_headed_table_and_form_fields_keep_their_values() -> None:
    page = """## System requirements

| Quantity | Value |
| --- | --- |
| Default | 12 V |

## Physical dimensions

Housing width:

Minimum: 15 cm
Maximum: 19 cm

Housing height:

Minimum: 3 cm
Maximum: 7 cm
"""
    for reply in replies(page, "What are the system requirements?"):
        assert "System requirements" in reply and "Default | 12 V" in reply
        assert "Housing" not in reply
    for reply in replies(page, "What is the housing width?"):
        assert "Physical dimensions" in reply and "Minimum: 15 cm\nMaximum: 19 cm" in reply
        assert "Housing height" not in reply


def test_explicit_date_selects_the_requested_day_before_latest() -> None:
    page = """## Daily rates

| Date | 10 Yr |
| --- | --- |
| 11/19/2026 | 5.04 |
| 11/20/2026 | 4.92 |
"""
    question = "What was the 10-year rate at the November 19, 2026 close?"
    for reply in replies(page, question):
        assert "| 11/19/2026 | 5.04 |" in reply
        assert "| 11/20/2026 |" not in reply
