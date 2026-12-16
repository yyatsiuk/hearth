"""The record registry: finance first, at most three, and silence on every unrelated panel
question (the example panel in evals/example-panel and the made-up rows below)."""

import json
from datetime import date
from pathlib import Path

import pytest

from hearth.answers.records.publisher_records import HELPERS, records, style

TODAY = date(2026, 11, 26)
EXAMPLE = Path(__file__).resolve().parents[2] / "evals" / "example-panel" / "questions.jsonl"
# Made-up questions in the panel's shape, each for a helper that answers it.
MADE_UP = [
    {"id": "finance-franc-pound", "question": "What was the European Central Bank's euro "
     "reference rate for the Swiss franc and the pound sterling on its last published day?"},
    {"id": "local-forecast-high", "question": "What high temperature does the National "
     "Weather Service forecast for Saturday at 39.74, -104.99?"},
    {"id": "local-forecast-low", "question": "What low temperature does the National Weather "
     "Service forecast for Saturday night at 39.74, -104.99?"},
    {"id": "research-cpi", "question": "What 12-month change in the Consumer Price Index did "
     "the Bureau of Labor Statistics report in its latest release?"},
    {"id": "research-unemployment", "question": "What national unemployment rate did the "
     "latest BLS Employment Situation release report?"},
    {"id": "research-mortgage", "question": "What is the latest 30-year fixed mortgage rate "
     "average in Freddie Mac's weekly survey?"},
    {"id": "legal-naturalization-fee", "question": "What is the USCIS filing fee for Form "
     "N-400 in the current fee schedule?"},
    {"id": "developer-flask-release", "question": "What is the latest release of the Flask "
     "web framework on GitHub, and its version number?"},
]  # fmt: skip
PANEL = [
    *(
        json.loads(line)
        for line in EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ),
    *MADE_UP,
]
# The panel questions a helper answers, each with its record: the ECB's reference rate and
# the NWS point forecast at the coordinates the question gives.
ANSWERED = {
    "finance-franc-pound": "rates",
    "local-forecast-high": "weather",
    "local-forecast-low": "weather",
    # BLS's latest releases: the CPI release states the latest 12-month change (or that it
    # is unavailable), the Employment Situation release the national unemployment rate.
    "research-cpi": "bls",
    "research-unemployment": "bls",
    # Freddie Mac's weekly survey file: the latest 30-year average and its week.
    "research-mortgage": "mortgage",
    # The G-1055 fee schedule holds the row of the form the question names.
    "legal-naturalization-fee": "uscis_fees",
    # GitHub's search finds the project, whose latest release is the project's newest.
    "developer-flask-release": "releases",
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
    (rate,) = records(by_id["finance-franc-pound"], TODAY)
    assert rate.url.startswith("https://data-api.ecb.europa.eu/service/data/EXR/D.CHF+GBP.EUR.")
    (high,) = records(by_id["local-forecast-high"], TODAY)
    assert high.url == "https://api.weather.gov/points/39.74,-104.99"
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
           "releases", ["Kubernetes Gateway API"]),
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


# The fresh-facts and civic task wordings of 2026-11-26 (W1-W12, G1-G12); G2 and G6 name
# another program and other forms than the originals.
TASKS_R3 = {
    'W1': (
        'The forecast for Saturday 2026-11-28 in Truckee, CA: high and low temperature,'
        ' chance and amount of snow, wind, from the National Weather Service, with the '
        'time the forecast was issued.'
        , 'weather', ['Saturday']),
    'W2': (
        'The NFL games played on Thanksgiving Day 2026 (today): for each, the teams, '
        'kickoff time, and the final score or the current status.'
        , 'scores', ['2026-11-26']),
    'W3': (
        'The current USD to EUR and USD to JPY exchange rates with the time of each '
        "quote, and the European Central Bank's euro reference rate for the US dollar "
        'on its last published day.'
        , 'rates', ['JPY per euro']),
    'W4': (
        'Earthquakes of magnitude 4.0 or larger in California in the last 7 days: time,'
        ' place and magnitude from the USGS.'
        , 'quakes', ['since 2026-11-19']),
    'W5': (
        'Is regular gasoline cheaper today in California or in Nevada, and in the '
        'Oakland or the Reno metro area? Average prices from AAA with their date.'
        , 'gas', ['CA', 'NV']),
    'W6': (
        'Air quality right now in Fresno, CA compared with Salt Lake City, UT: the AQI,'
        ' the main pollutant and the time of each reading.'
        , None, []),
    'W7': (
        'United flight 1 (San Francisco to Singapore) and Delta flight 1 (New York JFK '
        'to London Heathrow) today: scheduled and estimated departure and arrival times'
        ' and the status of each.'
        , None, []),
    'W8': (
        "The current 30-year fixed mortgage rate from Freddie Mac's weekly survey "
        "compared with Mortgage News Daily's daily index: each figure with its date."
        , 'mortgage', ['30- and 15-year']),
    'W9': (
        'What time does the sun set today (2026-11-26) in Anchorage, AK, and how long '
        'is the day?'
        , None, []),
    'W10': (
        'The latest US Consumer Price Index release: the headline 12-month change, the '
        'month it refers to, the release date and the date of the next release, from '
        'the Bureau of Labor Statistics.'
        , 'bls', ['CPI-U']),
    'W11': (
        'The current federal funds target range, the date it was set, and the date of '
        'the next FOMC meeting.'
        , 'fed', ['fed funds', 'FOMC calendar']),
    'W12': (
        'Is Interstate 80 over Donner Summit open right now, and are chain controls in '
        'effect? From Caltrans, with the time of the report.'
        , None, []),
    'G1': (
        'Bills on artificial intelligence introduced in the current US Congress that '
        'have passed at least one chamber: bill number, title, sponsor, latest action '
        'and its date.'
        , None, []),
    'G2': (
        'Federal Register documents published in the last 14 days by the Department of '
        'Homeland Security about E-Verify: title, document type, publication date, document'
        ' number and link.'
        , 'register', ['published 2026-11-12 to 2026-11-26']),
    'G3': (
        'US Supreme Court opinions issued in the current term so far: case name, docket'
        " number, date and the author of the opinion, from the Court's own site."
        , 'scotus', ['October Term 2026']),
    'G4': (
        'Building permits issued in the last 30 days for new residential construction '
        'in Austin, TX: five, with permit number, issue date, address and description, '
        "from the city's open data."
        , None, []),
    'G5': (
        'Compare the 2026 state minimum wage in California, Washington and Texas, each '
        'with the effective date and the state agency page that states it.'
        , 'minimum_wage', ['CA, WA, TX']),
    'G6': (
        'What are the current USCIS filing fees for Form N-400 and Form N-600, and when'
        " did the fee schedule take effect? From USCIS's own pages."
        , 'uscis_fees', ['N-400, N-600']),
    'G7': (
        'How do the 2026 federal income tax standard deduction amounts compare with '
        '2025 for single and married filing jointly? From IRS releases, with their '
        'dates.'
        , None, []),
    'G8': (
        'Which is larger by population in the latest Census Bureau estimates, Austin, '
        'TX or San Jose, CA? Give each estimate, its reference date and the table or '
        'release it is from.'
        , None, []),
    'G9': (
        'Is the comment period open for any proposed rule from the Environmental '
        'Protection Agency on PFAS published this year? Docket number, comment deadline'
        ' and link.'
        , None, []),
    'G10': (
        'The current status of Senate bill S. 1 of the current Congress: latest action '
        'and date.'
        , None, []),
    'G11': (
        'What is the sales tax rate in Seattle, WA right now (state plus local), from '
        'the state revenue department, with its effective date?'
        , None, []),
    'G12': (
        'When is the next federal holiday on which US Postal Service post offices are '
        "closed, from USPS's own page?"
        , None, []),
}  # fmt: skip
TASKS.update(TASKS_R3)


@pytest.mark.parametrize("task", sorted(TASKS))
def test_each_task_wording_names_the_record_that_answers_it_or_nothing(task: str) -> None:
    question, helper, asked = TASKS[task]
    fired = [name for name, run in HELPERS if run(question, TODAY)]
    assert fired == ([helper] if helper else [])
    found = records(question, TODAY)
    assert [r.title.rsplit(" · ", 1)[-1] for r in found] == asked or all(
        a in r.title for a, r in zip(asked, found, strict=True)
    )
