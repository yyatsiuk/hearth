"""Which publisher records answer a finance question; real phrasings, including misses."""

import json
from datetime import date

import pytest

from hearth.answers.records.finance_records import finance_records, symbol_names

TODAY = date(2026, 11, 26)  # a Thursday
NASDAQ = "https://www.nasdaq.com/market-activity/"
OWN = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK="
WEEK = tuple(
    f"{NASDAQ}earnings?date=2026-{day}" for day in ("11-30", "12-01", "12-02", "12-03", "12-04")
)


@pytest.mark.parametrize(
    ("question", "addresses"),
    [
        (
            "Price, market cap, trailing and forward P/E, dividend yield and 52-week range "
            "for COST, WMT and TGT",
            (f"{NASDAQ}stocks/cost", f"{NASDAQ}stocks/wmt", f"{NASDAQ}stocks/tgt"),
        ),
        ("What is MSFT's stock price right now?", (f"{NASDAQ}stocks/msft",)),
        ("$NVDA dividend yield?", (f"{NASDAQ}stocks/nvda",)),
        ("When does Costco (NASDAQ: COST) report earnings next?", (f"{NASDAQ}stocks/cost",)),
        (
            "Which five S&P 500 companies with the largest market cap report earnings next week?",
            WEEK,
        ),
        (
            "Which companies report earnings on December 1, 2026?",
            (f"{NASDAQ}earnings?date=2026-12-01",),
        ),
        ("earnings calendar for 2026-12-03", (f"{NASDAQ}earnings?date=2026-12-03",)),
        ("Who reports earnings today?", (f"{NASDAQ}earnings",)),
        ("Insider transactions at NVDA in the last 90 days", (OWN + "NVDA",)),
        ("Have any insiders sold shares of AAPL recently?", (OWN + "AAPL",)),
        ("Form 4 filings for CIK 1045810 since August", (OWN + "0001045810",)),
        ("When is MSFT's next earnings call? Give the date.", (f"{NASDAQ}stocks/msft",)),
        (
            "Does MRVL report earnings on Dec 1?",
            (f"{NASDAQ}earnings?date=2026-12-01", f"{NASDAQ}stocks/mrvl"),
        ),
    ],
)
def test_plain_finance_questions_name_the_records_that_answer_them(
    question: str, addresses: tuple[str, ...]
) -> None:
    assert finance_records(question, today=TODAY) == addresses


@pytest.mark.parametrize(
    "question",
    [
        "What is the price of a Tesla Model 3?",
        "What is the 10-year Treasury yield today?",
        "Who is the CEO of NVIDIA?",
        "How do I calculate a P/E ratio?",
        "Insider trading rules for employees",
        "What did Apple say on its last earnings call?",
        "WHAT IS THE PRICE OF GOLD TODAY",
        "How does Python's asyncio event loop work?",
        "Is the ETF expense ratio for an IPO fund high?",
        "What was AAPL's closing price on 2026-11-20?",
        # The health run's H5: an agency beside "quote" as a verb is not a share quote.
        "Does the FDA label for apixaban warn about taking it with ibuprofen or other NSAIDs? "
        "Quote the label's words and name the label version or date.",
        # Hard-task panel wordings: what was said on a call, not when it was, nor "URL" as a
        # symbol.
        "In the latest Microsoft earnings call held by November 23, 2026, what amount of "
        "finance leases did management say it recognized that quarter?",
        "According to the Motley Fool transcript of MSFT's Q1 earnings call, what capex "
        "figure did Amy Hood give? Cite a supporting URL.",
        # Real-task panel wordings: abbreviations beside a price that is not a share price.
        "What 12-month change in the headline PCE price index does BEA report in its latest "
        "Personal Income and Outlays release? Give the reference month and release date. "
        "Include the publisher's own as-of date or reference period and the supporting "
        "primary-source URL.",
        "What is the lowest regular gasoline price per gallon currently displayed on "
        "GasBuddy's Tucson city list? Name the station. Include the publisher's own as-of "
        "date or reference period and the supporting primary-source URL.",
        "What current Amazon price does Camelcamelcamel track for the Acme QX100 TV "
        "(ASIN B0ZZZZ0001)? Include the publisher's own as-of date or reference period and "
        "the supporting primary-source URL.",
    ],
)
def test_questions_without_a_named_company_or_finance_ask_return_nothing(question: str) -> None:
    assert finance_records(question, today=TODAY) == ()


def test_company_names_resolve_only_through_a_published_symbol_record() -> None:
    directory = json.dumps(
        {
            "0": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
            "1": {"cik_str": 1652044, "ticker": "GOOGL", "title": "Alphabet Inc."},
            "2": {"cik_str": 1652044, "ticker": "GOOG", "title": "Alphabet Inc."},
        }
    ).encode()
    names = symbol_names(directory)
    question = "What's Microsoft's P/E ratio?"
    assert finance_records(question, today=TODAY) == ()
    assert finance_records(question, today=TODAY, names=names) == (f"{NASDAQ}stocks/msft",)
    # Two share classes under one name: the name does not identify one symbol.
    assert finance_records("Alphabet stock price", today=TODAY, names=names) == ()
