"""The same source rows should answer query scrape and URL-directed evidence."""

import io
from datetime import UTC, datetime

import pytest
import xlsxwriter

from hearth.answers.evidence.compose import render
from hearth.answers.passages.label_rows import continues
from hearth.answers.passages.select import select
from hearth.engine.html import html_markdown
from hearth.engine.office.reader import xlsx_markdown
from hearth.models import Document, SearchResponse, SearchResult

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


def test_pdf_fee_exception_beats_general_fee_for_the_same_form() -> None:
    source = """# Fee schedule

<!-- page 15 -->

Form Number and Title Filing Category Fee(s)

General filing, unless noted below.

X-200 Application for Permanent Membership for an applicant over the age of 14

Paper Filing: $540

Online Filing: $420

| If under 14 and applying concurrently with one parent. | Paper Filing: $220 Online Filing: $200 |
| --- | --- |
| If you are applying from overseas. | $120 |
"""
    for reply in replies(
        source,
        "What is the X-200 online fee for a child under 14 filing concurrently with one parent?",
    ):
        assert "<!-- page 15 -->" in reply and "X-200 Application" in reply
        assert "Online Filing: $200" in reply and "$420" not in reply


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


def test_comparison_table_selects_field_headings_with_both_models_values() -> None:
    page = """## Compare models

| ## Model A | ## Model B |
| --- | --- |
| ### Finish | ### Finish |
| Dark green | Bright blue |
| ### Dimensions and weight | ### Dimensions and weight |
| 190 g | 212 g |
| ### Power and battery | ### Power and battery |
| 4,700 mAh | 5,000 mAh |
| ### Memory and storage | ### Memory and storage |
| 128 GB | 256 GB |
"""
    for reply in replies(page, "Compare battery, weight and storage"):
        assert "Model A" in reply and "Model B" in reply
        assert "| 4,700 mAh | 5,000 mAh |" in reply
        assert "| 190 g | 212 g |" in reply
        assert "| 128 GB | 256 GB |" in reply
        assert "Bright blue" not in reply


def test_comparison_table_accepts_a_field_heading_written_once() -> None:
    # A heading cell across the whole table is written in its first column only.
    page = """## Compare models

| ## Model A | ## Model B |
| --- | --- |
| ### Finish |  |
| Dark green | Bright blue |
| ### Dimensions and weight |  |
| 190 g | 212 g |
| ### Power and battery |  |
| 4,700 mAh | 5,000 mAh |
"""
    for reply in replies(page, "Model A weight"):
        assert "### Dimensions and weight" in reply
        assert "| 190 g | 212 g |" in reply
        assert "Bright blue" not in reply and "mAh" not in reply


@pytest.mark.parametrize(
    "second", ["", "### Dimensions and weight[4](https://example.com/specs#note-4)"]
)
def test_a_note_mark_on_a_field_heading_does_not_hide_the_field(second: str) -> None:
    heading = "### Dimensions and weight[4](https://example.com/specs#note-4)"
    notes = "\n\n".join(
        f"- {n}\n\n  Recycled material is at least {n}% of the part by weight."
        for n in range(5, 12)
    )
    page = f"""## Compare models

| ## Model A | ## Model B |
| --- | --- |
| ### Finish |  |
| Dark green | Bright blue |
| {heading} | {second} |
| 6 in (height) x 2.8 in (width)<br>7.2 oz | 6.4 in (height) x 3 in (width)<br>8 oz |

{notes}
"""
    excerpt = select(page, "weight ounces", 600)
    assert "7.2 oz" in excerpt.text and "8 oz" in excerpt.text


def test_owned_schedule_keeps_distinct_rows_after_an_empty_first_column() -> None:
    page = """## Showtimes on Monday

| Programs | Programs | Programs |
| --- | --- | --- |
| | Clockwork | 12:15 |
| | Cardinal | 13:00 |
| | Golden Hour | 15:25 |
| Classics | Classics | Classics |
| | Old School | 18:45 |
| | Last Light | 19:40 |
"""
    excerpt = select(page, "Showtimes on Monday", 180)
    assert "| | Clockwork | 12:15 |" in excerpt.text
    assert "| | Cardinal | 13:00 |" in excerpt.text
    assert "| Programs | Programs | Programs |" in excerpt.text
    assert excerpt.omitted_rows > 0 and len(excerpt.text) <= 180


def test_schedule_scope_keeps_requested_station_and_its_neighbors() -> None:
    page = """## Southbound weekday

| Station | Train 3 | Train 5 |
| --- | --- | --- |
| Lake Town | 6:20 | 6:40 |
| S. Lake Town | 6:25 | 6:45 |

## Northbound weekday morning

| Station | Train 4 | Train 6 |
| --- | --- | --- |
| S. Lake Town | 7:11 | 7:26 |
| Lake Town | 7:15 | 7:30 |
| Riverside | 7:19 | 7:34 |
"""
    # Source rows must remain intact, including the neighbors within the same timetable.
    reply = select(page, "Northbound weekday morning trains from Lake Town", 500).text
    assert "| Lake Town | 7:15 | 7:30 |" in reply
    assert "| Riverside | 7:19 | 7:34 |" in reply
    assert "6:40" not in reply


def test_label_and_value_stay_together_in_plain_field_pairs() -> None:
    page = (
        """# Product stock

Ships from

Warehouse Three

Sold by

[Independent Books](https://example.com/books)

Returns

30 days
"""
        + "\nUnrelated item questions.\n" * 80
    )
    result = select(page, "Who ships from and who is it sold by?", 350)
    assert "Ships from\n\nWarehouse Three" in result.text
    assert "Sold by\n\n[Independent Books]" in result.text


def test_price_list_preserves_indented_details_and_reports_omitted_items() -> None:
    page = """# Cheap fuel prices in Lake Town

- North Bay

  121 Park St

  $4.10

  Cash
- Sun Stop

  98 Hill Rd

  $4.30
- Motor Shop

  10 Lake Ave

  $4.55
- Quick Pump

  55 Lake Ave

  $4.80
"""
    result = select(page, "Where is the cheapest fuel in Lake Town?", 190)
    assert "North Bay\n\n  121 Park St\n\n  $4.10\n\n  Cash" in result.text
    assert "Sun Stop\n\n  98 Hill Rd\n\n  $4.30" in result.text
    assert result.omitted_items > 0 and len(result.text) <= 190


def test_preformatted_release_lead_can_answer_without_release_in_query() -> None:
    page = """# Employment bulletin

```
Transmission embargo

9:00 a.m. Friday, November 6, 2026

Contact: 555-0100
Contact: 555-0100
Contact: 555-0100
Contact: 555-0100

                   THE EMPLOYMENT SITUATION - OCTOBER 2026

The unemployment rate fell to 4.1 percent, the office reported.
```
"""
    result = select(page, "What was the October unemployment rate?", 175)
    assert "unemployment rate fell to 4.1 percent" in result.text


def test_code_list_row_keeps_the_column_names_below_the_caption() -> None:
    page = """## Application charges

| New permits | New permits | New permits | Back to top |
| --- | --- | --- | --- |
| **Codes** | **Description** | **Standard charge** | **Reduced charge** |
| 1300/2300/3300 | Paper copy | 100.00 | 20.00 |
| 1350/2350/3350 | Certified copy | 200.00 | 40.00 |
"""
    excerpt = select(page, "What is the standard charge for code 2300?", 300)
    assert (
        "| **Codes** | **Description** | **Standard charge** | **Reduced charge** |" in excerpt.text
    )
    assert "| 1300/2300/3300 | Paper copy | 100.00 | 20.00 |" in excerpt.text
    assert "Certified copy" not in excerpt.text


def test_rate_row_includes_qualifying_headers_from_its_group() -> None:
    page = """# Deposit rates

| Product | Monday | Tuesday |
| --- | --- | --- |
| Regional accounts | | |
| Standard | | |
| 6-month | 2.30 | 2.40 |
| 1-year | 3.20 | 3.35 |
| Commercial | | |
| 6-month | 1.90 | 2.10 |
| 1-year | 2.65 | 2.75 |
"""
    excerpt = select(page, "What is the regional standard 1-year rate on Tuesday?", 350)
    assert "| Regional accounts | | |\n| Standard | | |" in excerpt.text
    assert "| 1-year | 3.20 | 3.35 |" in excerpt.text
    assert "2.65" not in excerpt.text


def test_latest_dated_row_uses_year_and_keeps_the_topic() -> None:
    page = """# Service prices

## Standard transfer charge

## 2024

| Date | Charge |
| --- | --- |
| December 12 | $14 |

## 2025

| Date | Charge |
| --- | --- |
| January 5 | $15 |
| May 9 | $16 |

## Unrelated permit charge

## 2026

| Date | Charge |
| --- | --- |
| January 1 | $55 |
"""
    excerpt = select(page, "What is the current standard transfer charge?", 220)
    assert "Standard transfer charge" in excerpt.text and "## 2025" in excerpt.text
    assert "| May 9 | $16 |" in excerpt.text
    assert "January 5" not in excerpt.text and "$55" not in excerpt.text


def test_price_heading_keeps_adjacent_numeric_detail_and_sentence_joiner() -> None:
    page = """# Plans

## Premium

More for teams

$45

per month

MPG Est. City/Hwy Rating

- Shared account

## Included features:

- 12,000 compute minutes

## Advanced

$65

- 30,000 compute minutes
"""
    excerpt = select(page, "Premium plan cost and compute allowance", 280)
    assert "## Premium" in excerpt.text and "$45" in excerpt.text
    assert "MPG Est. City/Hwy Rating" in excerpt.text
    assert "12,000 compute minutes" in excerpt.text and "30,000" not in excerpt.text


def test_footnoted_product_fields_can_keep_multiple_options() -> None:
    page = (
        """# Product specifications

Capacity[1](https://example.com/guide#note-1)

**Basic**
- 128GB

**Plus**
- 256GB

Display

**Basic**
- Large screen

Power and Battery[2](https://example.com/guide#note-2)

**Basic**

**Playback**
Up to 10 hours

**Plus**

**Playback**
Up to 12 hours

Service
"""
        + "\nThis is a long supplementary specification.\n" * 80
    )
    excerpt = select(page, "Compare storage and battery for both product models", 400)
    for value in ("- 128GB", "- 256GB", "Up to 10 hours", "Up to 12 hours"):
        assert value in excerpt.text
    assert "Large screen" not in excerpt.text


def test_pdf_fee_printed_before_its_form_label_stays_with_it() -> None:
    # uscis.gov G-1055, 2026-11-26: one form's paper fee is printed on the line
    # above the form's name and the online fee two lines below it, and the reply showed
    # the name with "if applicable" and skipped both amounts.
    filler = "\n\n".join(f"Paragraph {n} on how to pay by card or by bank." for n in range(40))
    page = f"""# Fee schedule

{filler}

<!-- page 10 -->

Form Number and Title Filing Category Fee(s)

General filing Paper Filing: $715 plus additional fees,

X-140 Immigrant Petition for Alien Workers (example.gov/x-140)

if applicable

Online Filing: $665 plus additional fees,

if applicable

Additional Fees:

1. Asylum Program Fee a. If you are filing as a Regular Petitioner b. If filing as a Nonprofit

a. $600 b. $0

General filing $930

X-191 Application for Relief Under Former Section 212(c) (example.gov/x-191)

{filler}
"""
    for reply in replies(page, "X-140 Immigrant Petition for Alien Workers filing fee"):
        assert "Paper Filing: $715" in reply and "Online Filing: $665" in reply
        assert "a. $600 b. $0" in reply and "$930" not in reply


def _renewal_fees(continuations: int, services: int = 0) -> str:
    rows = ["| Renewal | Paper | $21 |"]
    rows += [f"|  | Option {chr(66 + n)} | ${30 + n} |" for n in range(continuations)]
    rows += [f"| Service {n} | Mail | ${40 + n} |" for n in range(services)]
    return (
        "## Processing charges\n\n| Service | Condition | Price |\n| --- | --- | --- |\n"
        + "\n".join(rows)
        + "\n\n## About\n\nEnd of the page.\n"
    )


def test_a_row_with_a_long_run_of_continuation_lines_keeps_every_line() -> None:
    page = _renewal_fees(7, services=6)

    options = [f"| Option {chr(66 + n)} | ${30 + n} |" for n in range(7)]
    tight = select(page, "Renewal option H price", 300)
    assert all(option in tight.text for option in options)
    assert tight.omitted_rows == 6  # only the six other services are left out
    roomy = select(page, "Renewal option H price", 3000)
    assert all(option in roomy.text for option in options) and roomy.omitted_rows == 0


def test_continuation_lines_that_do_not_fit_are_counted_as_omitted() -> None:
    page = _renewal_fees(30)

    excerpt = select(page, "Renewal price", 400)

    # Lines of the run that are not shown are part of what the reply says it left out.
    assert excerpt.omitted_rows > 0
    shown = sum(1 for line in excerpt.text.splitlines() if "| Option " in line)
    assert 3 < shown < 30 and len(excerpt.text) <= 400


_GAP = "<br><br><br><br>"


def _battery_cell(typical: int, minimum: int, charge: int) -> str:
    return _GAP.join(
        (
            "30+ hour battery life",
            f"Typical {typical} mAh (minimum {minimum} mAh)",
            f"Fast charging up to {charge}% in about 30 minutes, charger sold separately",
            "Wireless charging up to 25W",
        )
    )


_SPEC_TABLE = f"""# Phone X and Phone X XL specs

## Explore the specs.

| ## Phone X | ## Phone X XL |
| --- | --- |
| ### Display |  |
| 6.3 in OLED<br><br>120 Hz | 6.8 in OLED<br><br>120 Hz |
| ### Battery and charging |  |
| {_battery_cell(4850, 4707, 55)} | {_battery_cell(5115, 5000, 75)} |
| ### Memory and storage |  |
| 16GB RAM<br><br>256GB, 512GB, 1TB | 16GB RAM<br><br>512GB, 1TB |
| ### Dimensions |  |
| 150 x 72 mm | 162 x 77 mm |
"""
_SPEC_QUESTION = "Phone X tech specs: storage options and typical battery capacity (mAh)"


def _orphan_headings(text: str) -> list[str]:
    """Field heading rows shown with no value row beneath them."""
    lines = text.splitlines()
    return [
        line
        for n, line in enumerate(lines)
        if line.startswith("| ### ")
        and not (n + 1 < len(lines) and lines[n + 1].startswith("| ") and "###" not in lines[n + 1])
    ]


@pytest.mark.parametrize("limit", range(300, 1300, 50))
def test_a_field_heading_never_stands_without_its_values_when_a_wide_table_is_split(
    limit: int,
) -> None:
    excerpt = select(_SPEC_TABLE, _SPEC_QUESTION, limit)

    assert len(excerpt.text) <= limit
    assert _orphan_headings(excerpt.text) == []
    # Whatever the table is cut to, it keeps its two column names.
    if "| ### " in excerpt.text:
        assert "| ## Phone X | ## Phone X XL |" in excerpt.text


def test_both_requested_fields_come_with_their_values_when_the_table_fits_both() -> None:
    for reply in replies(_SPEC_TABLE, _SPEC_QUESTION):
        assert "| ## Phone X | ## Phone X XL |" in reply
        assert "Typical 4850 mAh" in reply and "Typical 5115 mAh" in reply
        assert "256GB, 512GB, 1TB" in reply and "512GB, 1TB" in reply
        assert "150 x 72 mm" not in reply and "6.3 in OLED" not in reply


def test_a_field_heading_followed_by_another_heading_stays_its_own_unit() -> None:
    page = _SPEC_TABLE.replace(
        "| ### Dimensions |  |\n| 150 x 72 mm | 162 x 77 mm |\n",
        "| ### Dimensions |  |\n| ### Weight |  |\n| 190 g | 212 g |\n",
    )
    excerpt = select(page, "Phone X weight in grams", 400)

    assert "| 190 g | 212 g |" in excerpt.text
    assert "| ### Weight |  |" in excerpt.text
    assert "150 x 72 mm" not in excerpt.text and "Dimensions" not in excerpt.text


def test_comparison_values_keep_their_continuation_under_a_field_heading() -> None:
    record = [("### Battery", ""), ("Typical 4850 mAh", "Typical 5115 mAh")]
    assert continues(record, ("", "charger sold separately"))
    assert not continues(record, ("### Display", ""))
