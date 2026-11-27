"""The record registry: finance first, at most three, and silence on every unrelated panel
question (evals/real-tasks and evals/hard-tasks)."""

import json
from datetime import date
from pathlib import Path

import pytest

from hearth.publisher_records import HELPERS, records, style

TODAY = date(2026, 11, 26)
EVALS = Path(__file__).resolve().parents[2] / "evals"
PANEL = [
    json.loads(line)
    for name in ("real-tasks", "hard-tasks")
    for line in (EVALS / name / "questions.jsonl").read_text().splitlines()
    if line.strip()
]
# The panel questions a helper answers, each with its record: the ECB's reference rate and
# the NWS point forecast at the coordinates the question gives.
ANSWERED = {
    "finance-euro-dollar": "rates",
    "local-tahoe-high": "weather",
    "local-tahoe-low": "weather",
}


@pytest.mark.parametrize("case", PANEL, ids=[case["id"] for case in PANEL])
def test_each_helper_is_silent_on_every_panel_question_it_does_not_answer(
    case: dict[str, str],
) -> None:
    fired = {name for name, helper in HELPERS if helper(case["question"], TODAY)}
    expected = {ANSWERED[case["id"]]} if case["id"] in ANSWERED else set()
    assert fired == expected


def test_the_panel_answers_name_the_records_that_answer_them() -> None:
    by_id = {case["id"]: case["question"] for case in PANEL}
    (rate,) = records(by_id["finance-euro-dollar"], TODAY)
    assert rate.url.startswith("https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.")
    (high,) = records(by_id["local-tahoe-high"], TODAY)
    assert high.url == "https://api.weather.gov/points/38.94,-119.99"
    assert high.title.endswith("· Saturday")


def test_finance_comes_first_and_keeps_a_week_of_calendars() -> None:
    week = records("Which companies report earnings next week?", TODAY)
    assert len(week) == 5 and all("earnings?date=" in r.url for r in week)
    trials = records("Compare NCT00000001, NCT00000002, NCT00000003 and NCT00000004", TODAY)
    assert len(trials) == 3


def test_a_reply_shows_only_the_records_the_call_named() -> None:
    url = "https://api.openalex.org/authors?search=A+B"
    assert style(url, "OpenAlex's own author record · A B") == "whole"
    assert style("https://api.weather.gov/points/1,2", "NWS's own point forecast · x") == "focus"
    # The same address found by the search is a primary source, not a record the call named.
    assert style(url, "Authors matching A B") is None
    assert style("https://www.nasdaq.com/market-activity/stocks/msft", "MSFT quote") is None


# The wordings of the 2026-11-26 health and research tasks, and what each must name: the
# helper and the asked part of each record's title (its last part), or nothing.
TASKS = {
    "H1": ("Clinical trials currently recruiting adults with type 1 diabetes within 50 miles of "
           "Boston, MA: five, with the trial identifier, title, phase, sponsor, site and the date "
           "the record was last updated.",
           "trials", ["type 1 diabetes, adults within 50 mi of Boston, MA"]),
    "H2": ("Drug recalls the FDA has published in the last 30 days for blood pressure medicines: "
           "product, company, reason, recall class and date.",
           "recalls", ["reported 2026-10-27 to 2026-11-26"]),
    "H3": ("The three most recent randomized controlled trials on semaglutide and heart failure "
           "indexed in PubMed: title, journal, publication date and identifier.",
           "pubmed", ["newest first"]),
    "H4": ("The adult vaccines the CDC currently recommends at age 65 and over, with the "
           "schedule page's own \"last reviewed\" or version date.", None, []),
    "H5": ("Does the FDA label for apixaban warn about taking it with ibuprofen or other NSAIDs? "
           "Quote the label's words and name the label version or date.",
           "labels", ["apixaban"]),
    "H6": ("Compare the usual adult starting dose and the boxed warnings of sertraline and "
           "escitalopram from their current FDA labels.",
           "labels", ["sertraline", "escitalopram"]),
    "H7": ("What do the latest US Preventive Services Task Force recommendations say about "
           "colorectal cancer screening ages, the grade of each, and when were they issued?",
           None, []),
    "H8": ("Hospital comparison: the overall star rating on Medicare's Care Compare for "
           "Massachusetts General Hospital and for Brigham and Women's Hospital, with the date "
           "of the data.", None, []),
    "H9": ("Is there a current FDA shortage listing for amoxicillin oral suspension? Status, the "
           "date it was last updated, and the reason given.", "shortages", ["amoxicillin"]),
    "H10": ("The current CDC guidance on how long a person with COVID-19 should stay home, with "
            "the page's update date.", None, []),
    "H11": ("What is the 2026 Medicare Part B standard monthly premium and the annual "
            "deductible, from Medicare's or CMS's own page?", None, []),
    "H12": ("The registration status, sponsor and primary completion date of clinical trial "
            "NCT04368728.", "trials", ["NCT04368728"]),
    "S1": ("The five most cited papers on retrieval-augmented generation published since 2023: "
           "title, authors, venue, year, citation count with its source and the date of the "
           "count, link.", "papers", ["retrieval-augmented generation"]),
    "S2": ("Free university-level courses on reinforcement learning with full video lectures, "
           "from 2023 or later: four, with institution, instructor, year, and links to the "
           "syllabus and the videos.", None, []),
    "S3": ("Survey papers from 2026 on evaluating LLM agents: three, with arXiv id, authors, "
           "submission date and a one-line statement of what each covers.", None, []),
    "S4": ("The official documentation page and the current stable version of the Kubernetes "
           "Gateway API, with the link to that version's release notes and its release date.",
           None, []),
    "S5": ("Yoshua Bengio's h-index and total citations, compared with Geoffrey Hinton's and "
           "Yann LeCun's; state the source and the date for each number.",
           "papers", ["Yoshua Bengio", "Geoffrey Hinton", "Yann LeCun"]),
    "S6": ("Which has more citations today: \"Attention Is All You Need\" or \"Deep Residual "
           "Learning for Image Recognition\"? Give counts from two independent sources.",
           "papers", ["Attention Is All You Need", "Deep Residual Learning for Image Recognition"]),
    "S7": ("Compare Coursera's Machine Learning Specialization, fast.ai's Practical Deep "
           "Learning for Coders and MIT 6.S191: length, cost, prerequisites and when each was "
           "last updated.", None, []),
    "S8": ("Of the papers that cite \"ReAct: Synergizing Reasoning and Acting in Language "
           "Models\" (2022), which three are the most cited, and what does each say it adds?",
           "papers", ["ReAct Synergizing Reasoning and Acting in Language Models"]),
    "S9": ("Was \"Mamba: Linear-Time Sequence Modeling with Selective State Spaces\" accepted at "
           "a peer-reviewed venue? Which one and when, from the venue's own record.", None, []),
    "S10": ("The top-1 ImageNet accuracy the original Vision Transformer paper reports for "
            "ViT-H/14, with the table it is in.", None, []),
    "S11": ("The authors, DOI, publication date and open-access status of the 2024 Nature paper "
            "on AlphaFold 3.", None, []),
    "S12": ("Five papers Fei-Fei Li has co-authored that were published in 2026, each with venue "
            "or arXiv id and date.", None, []),
}  # fmt: skip


@pytest.mark.parametrize("task", sorted(TASKS))
def test_each_task_wording_names_the_record_that_answers_it_or_nothing(task: str) -> None:
    question, helper, asked = TASKS[task]
    fired = [name for name, run in HELPERS if run(question, TODAY)]
    assert fired == ([helper] if helper else [])
    found = records(question, TODAY)
    assert [r.title.rsplit(" · ", 1)[-1] for r in found] == asked or all(
        a in r.title for a, r in zip(asked, found, strict=True)
    )
