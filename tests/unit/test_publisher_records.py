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
