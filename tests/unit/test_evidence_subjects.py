"""The disagreement line compares one subject's values, the publishing body's first.

Finance task F2 (2026-11-26): four companies' earnings dates printed "Sources differ" over
three companies' correct dates.
"""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.subjects import Witness, names
from hearth.answers.evidence.values import Citation, difference
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

EARNINGS = "Brightloom Corvane Tessaly third quarter fiscal 2027 earnings release date"
ANNOUNCED = "Brightloom Announces Date of Third Quarter Fiscal 2027 Results"


def test_subject_names_come_from_the_question() -> None:
    assert names(EARNINGS) == ("Brightloom", "Corvane", "Tessaly")
    # A capitalised first word alone is the sentence's start, not a name.
    assert names("Maximum weight of the Luna ferry in kilograms") == ("Luna",)
    assert names("When was the Luna ferry soundtrack released in March?") == ("Luna",)


def test_different_companies_dates_are_not_a_disagreement() -> None:
    claims = [
        Citation(0, "investor.brightloom.test", "2026-12-02", "Results to be released on Dec 2"),
        Citation(1, "portal.test", "2026-12-02", "its third quarter results will be released"),
        Citation(2, "ir.corvane.test", "2026-12-01", "Corvane results released December 1"),
        Citation(3, "ir.tessaly.test", "2026-12-03", "Tessaly to Release results December 3"),
    ]
    witnesses = {1: Witness(about=f"{ANNOUNCED} https://portal.test/news")}
    assert difference(claims, EARNINGS, witnesses=witnesses) == ""


def test_one_subjects_competing_dates_still_differ_and_name_the_subject() -> None:
    claims = [
        Citation(0, "investor.brightloom.test", "2026-12-02", "Results to be released on Dec 2"),
        Citation(2, "ir.corvane.test", "2026-12-01", "Corvane results released December 1"),
        Citation(4, "calendar.test", "2026-12-04", "Brightloom results released December 4"),
    ]
    line = difference(claims, EARNINGS, witnesses={})
    assert line.startswith("Sources differ about Brightloom")
    assert "2026-12-02" in line and "2026-12-04" in line and "2026-12-01" not in line


def test_the_bodys_own_value_comes_first_with_each_sources_date() -> None:
    question = "What is the maximum weight of the Luna ferry in kilograms?"
    claims = [
        Citation(0, "blog.test", "2,200 kg", "Luna ferry maximum weight: 2,200 kg."),
        Citation(1, "wire.test", "2,200 kg", "The Luna ferry has a maximum weight of 2,200 kg."),
        Citation(2, "lunaferries.test", "2,100 kg", "Maximum weight: 2,100 kg."),
    ]
    witnesses = {
        0: Witness(date="2025-03-01"),
        1: Witness(date="2025-04-02"),
        2: Witness(date="2026-06-01", own=True),
    }
    line = difference(claims, question, witnesses=witnesses)
    assert line.index("2,100 kg") < line.index("2,200 kg")
    assert "publisher's own page lunaferries.test" in line
    assert all(day in line for day in ("2026-06-01", "2025-03-01", "2025-04-02"))


def test_a_reply_about_three_companies_prints_no_false_disagreement() -> None:
    listed = [
        (
            "https://investor.brightloom.test/news",
            ANNOUNCED,
            "Results to be released on December 2, 2026, after market close.",
        ),
        (
            "https://portal.test/brightloom",
            ANNOUNCED,
            "The leading AI CRM today announced that its third quarter fiscal 2027 results "
            "will be released on Wednesday, December 2, 2026, after the close.",
        ),
        (
            "https://ir.corvane.test/call",
            "Corvane to Host Third Quarter Conference Call",
            "Corvane will host a conference call following the release of its third quarter "
            "fiscal 2027 results on Tuesday, December 1, 2026.",
        ),
        (
            "https://ir.tessaly.test/q3",
            "Tessaly to Release Third Quarter Results",
            "## Tessaly to Release Fiscal 2027 Third Quarter Results on December 3, 2026",
        ),
    ]
    response = SearchResponse(
        query=EARNINGS,
        results=tuple(SearchResult(title=title, url=url) for url, title, _ in listed),
    )
    docs = tuple(page(url, text=text) for url, _, text in listed)
    assert "Sources differ" not in render(response, docs, EARNINGS, 4000)
