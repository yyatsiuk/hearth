"""Each asked form's own section of a fee schedule shaped like Form G-1055 (record_forms)."""

from datetime import date

import pytest

from hearth.evidence import render
from hearth.evidence_official import PRIMARY_MARK
from hearth.models import SearchResponse, SearchResult
from hearth.record_forms import form_sections
from hearth.records_civic import uscis_fees
from tests.support.fake_engine import page

URL = "https://www.uscis.gov/sites/default/files/document/forms/g-1055.pdf"
# The shape of the real reading: a form's fee line sits before its title line (the PDF's
# columns), a premium-processing table in another form's section mentions the form, and a
# category-priced form's row says "Varies" and its fees are in an appendix.
SCHEDULE = "\n\n".join(
    [
        "<!-- page 1 -->",
        "Fee Schedule",
        "USCIS Form G-1055",
        "Form G-1055 Edition 11/19/26",
        "The table below presents the fees, currently in effect, for all USCIS forms.",
        "| Form Number and Title | Filing Category | Fee(s) |\n| --- | --- | --- |\n"
        "| I-130 Petition for Alien Relative (uscis.gov/i-130) | General filing | "
        "Paper Filing: $675 Online Filing: $625 |",
        "General filing, unless noted below.",
        "I-485 Application to Register Permanent Residence or Adjust Status for applicant over "
        "the age of 14 (uscis.gov/i-485)",
        "Paper Filing: $1,440",
        "Online Filing: $1,390",
        "| If under 14 years of age and submitting Form I-485 concurrently with the Form I-485 "
        "of one parent. | Paper Filing: $950 Online Filing: $900 |\n| --- | --- |",
        "Form G-1055 Edition 11/19/26",
        "<!-- page 10 -->",
        "General filing Paper Filing: $715 plus additional fees,",
        "[private text removed] (uscis.gov/i-140)",
        "Online Filing: $665 plus additional fees,",
        "Additional Fees: Asylum Program Fee a. $600 b. $0 c. $300",
        "General filing $930",
        "I-191 Application for Relief Under Former Section 212(c) (uscis.gov/i-191)",
        "| I-765 Application for Employment Authorization (uscis.gov/i-765) | Varies |  |",
        "I-907 Request for Premium Processing Service (uscis.gov/i-907)",
        "| Form I-140, Immigrant Petition for Alien Workers | EB-1, EB-2, or EB-3 | "
        "Paper Filing: $2,965* Online Filing: $2,965* |\n| --- | --- | --- |\n"
        "| Form I-539, Application to Extend/Change Nonimmigrant Status | F-1 | "
        "Paper Filing: $2,075* Online Filing: $2,075* |",
        "| Appendix C: I-765, Application for Employment Authorization |  |  |\n"
        "| --- | --- | --- |\n| Form Number and Title | Filing Category | Filing Fee |",
        "General filing for initial, replacement, or renewal EAD, unless noted below.",
        "I-765 Application for Employment Authorization (uscis.gov/i-765)",
        "Paper Filing: $520 Online Filing: $470",
        "| If you filed Form I-485 with a fee on or after April 1, 2024 and your Form I-485 is "
        "still pending. | Paper Filing: $260 Online Filing: $260 |\n| --- | --- |\n"
        "| If you have a pending Form I-485 that you filed before April 1, 2024, and you paid "
        "the Form I-485 filing fee. | Renewal: $0 |\n"
        + "\n".join(f"| Category (c)({n}) | $0 |" for n in range(40)),
    ]
)


def reply(question: str) -> str:
    (record,) = uscis_fees(question, date(2026, 11, 26))
    other = "https://www.uscis.gov/forms/filing-fees"
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(title=PRIMARY_MARK + record.title, url=record.url),
            SearchResult(title="Filing Fees", url=other),
        ),
    )
    docs = (page(URL, text=SCHEDULE), page(other, text="Pay your filing fee online. " * 40))
    return render(response, docs, question, 4000)


def test_two_forms_show_their_own_sections_never_the_premium_row() -> None:
    text = reply(
        "current USCIS filing fees for Form I-140 and Form I-765, and when the fee schedule "
        "took effect"
    )
    assert "Form G-1055 Edition 11/19/26" in text
    assert "**Form I-140 · its own section of the fee schedule**" in text
    assert "Paper Filing: $715" in text and "Online Filing: $665" in text
    assert "$2,965" not in text and "$2,075" not in text
    # A category-priced form: its general fee, then its first category rows, then a count.
    assert "Paper Filing: $520 Online Filing: $470" in text and "Paper Filing: $260" in text
    assert "more lines of this form's section left out" in text


def test_one_form_shows_its_own_fee() -> None:
    text = reply("USCIS filing fee for Form I-140")
    assert "Paper Filing: $715" in text and "$2,965" not in text


@pytest.mark.parametrize(
    ("question", "shown"),
    [
        ("In the November 19, 2026 edition of USCIS Form G-1055, what is the online I-485 filing "
         "fee for a child under 14 filing concurrently with one parent?", "Online Filing: $900"),
        ("In the November 19, 2026 edition of USCIS Form G-1055, what is the paper I-765 fee for "
         "an ordinary applicant with a still-pending I-485 filed with a fee on April 1, 2024?",
         "Paper Filing: $260"),
        ("In the November 19, 2026 edition of USCIS Form G-1055, what is the I-765 fee for a "
         "renewal EAD with a still-pending I-485 filed with the required fee on March 31, 2024?",
         "before April 1, 2024, and you paid the Form I-485 filing fee. | Renewal: $0 |"),
    ],
)  # fmt: skip
def test_the_panels_uscis_questions_get_the_forms_own_rows(question: str, shown: str) -> None:
    assert shown in reply(question)


def test_a_form_without_its_own_section_is_said_to_be_missing() -> None:
    text = form_sections(SCHEDULE, 2000, ["I-129"])
    assert "**Form I-129**: its own section was not found in this schedule" in text
    assert "$" not in text.split("**Form I-129**")[1]
    # A table row with its fee keeps its table's header.
    row = form_sections(SCHEDULE, 2000, ["I-130"])
    assert "| Form Number and Title | Filing Category | Fee(s) |" in row and "$675" in row
