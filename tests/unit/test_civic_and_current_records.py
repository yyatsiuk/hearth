"""Questions that select a public record and similar questions that select none."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.answers.records.civic import minimum_wage, register, scotus, uscis_fees
from hearth.answers.records.finance_records import finance_records
from hearth.answers.records.now import bls, fed, gas, mortgage, scores
from hearth.answers.records.releases import releases

TODAY = date(2026, 11, 26)


def controls(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


CASES = [
    (bls, "The latest US Consumer Price Index release: the headline 12-month change, the month "
          "it refers to, the release date and the date of the next release, from the Bureau of "
          "Labor Statistics.", ["https://www.bls.gov/news.release/cpi.nr0.htm"]),
    (bls, "What national unemployment rate does BLS report in its latest monthly Employment "
          "Situation release?", ["https://www.bls.gov/news.release/empsit.nr0.htm"]),
    (fed, "The current federal funds target range, the date it was set, and the date of the "
          "next FOMC meeting.",
     ["https://www.federalreserve.gov/monetarypolicy/openmarket.htm",
      "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"]),
    (mortgage, "The current 30-year fixed mortgage rate from Freddie Mac's weekly survey "
               "compared with Mortgage News Daily's daily index",
     ["https://www.freddiemac.com/pmms/docs/PMMS_history.csv"]),
    (scores, "The NFL games played on Thanksgiving Day 2026 (today): for each, the teams, "
             "kickoff time, and the final score or the current status.",
     ["https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=20261126"]),
    (scores, "NBA scores last night",
     ["https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=20261125"]),
    (gas, "Is regular gasoline cheaper today in California or in Nevada, and in the Oakland or "
          "the Reno metro area? Average prices from AAA with their date.",
     ["https://gasprices.aaa.com/?state=CA", "https://gasprices.aaa.com/?state=NV"]),
    (gas, "AAA average price regular gasoline today California versus Nevada, Oakland metro "
          "versus Reno metro",
     ["https://gasprices.aaa.com/?state=CA", "https://gasprices.aaa.com/?state=NV"]),
    (minimum_wage, "2026 state minimum wage in California, Washington and Texas with effective "
                   "dates, from the state agencies",
     ["https://www.dol.gov/agencies/whd/minimum-wage/state"]),
    (scotus, "US Supreme Court opinions issued in the current term so far: case name, docket "
             "number, date and the author of the opinion, from the Court's own site.",
     ["https://www.supremecourt.gov/opinions/slipopinion/26"]),
    (minimum_wage, "Compare the 2026 state minimum wage in California, Washington and Texas, "
                   "each with the effective date and the state agency page that states it.",
     ["https://www.dol.gov/agencies/whd/minimum-wage/state"]),
    (uscis_fees, "What are the current USCIS filing fees for Form N-400 and Form N-600, and when "
                 "did the fee schedule take effect?",
     ["https://www.uscis.gov/sites/default/files/document/forms/g-1055.pdf"]),
]  # fmt: skip


@pytest.mark.parametrize(("helper", "question", "urls"), CASES)
def test_questions_name_the_publishing_bodys_record(
    helper: object, question: str, urls: list[str]
) -> None:
    assert callable(helper)
    assert [r.url for r in helper(question, TODAY)] == urls


TWINS = [
    (bls, "What 12-month change in the headline PCE price index does BEA report in its latest "
          "release?"),
    (bls, "What is the latest inflation rate in the UK?"),
    (bls, "California unemployment rate in October from the state's own release"),
    (fed, "What is the New York Fed's latest effective federal funds rate?"),
    (fed, "By how many basis points did the dissenters want to RAISE the target range at the "
          "October 2026 FOMC meeting?"),
    (mortgage, "What does Bankrate say the average 30-year mortgage rate is today?"),
    (scores, "Which opponent did Golden State schedule at home in San Francisco on November 29, "
             "2026?"),
    (scores, "How many NFL games are played each season?"),
    (gas, "What is the lowest regular gasoline price per gallon currently displayed on "
          "GasBuddy's Tucson city list?"),
    (gas, "Natural gas prices at the Henry Hub in Texas this week"),
    (minimum_wage, "What is the federal minimum wage in Texas?"),
    (scotus, "Which justice recorded that she would deny the application for a stay in the "
             "November 2026 Supreme Court per curiam?"),
    (minimum_wage, "What general statewide minimum hourly wage did California announce for "
                   "January 1, 2027?"),
    (minimum_wage, "What minimum hourly wage did the City of Tucson set for January 1, 2027?"),
    (uscis_fees, "How long does USCIS take to process Form N-400?"),
    (register, "When did the FTC's final action restoring its pre-2024 Negative Option Rule "
               "text take effect?"),
]  # fmt: skip


@pytest.mark.parametrize(("helper", "question"), TWINS)
def test_twins_that_do_not_ask_for_the_record_name_nothing(helper: object, question: str) -> None:
    assert callable(helper)
    assert helper(question, TODAY) == ()


def test_the_register_search_says_its_window_and_sends_or_as_the_registers_bar() -> None:
    (record,) = register(
        "Federal Register documents published in the last 14 days by the Department of "
        "Homeland Security about E-Verify: title, document type, publication date",
        TODAY,
    )
    asked = controls(record.url)
    assert asked["conditions[agencies][]"] == "homeland-security-department"
    assert asked["conditions[term]"] == '"E-Verify"'
    assert asked["conditions[publication_date][gte]"] == "2026-11-12"
    assert asked["conditions[publication_date][lte]"] == "2026-11-26"
    assert record.title.endswith("published 2026-11-12 to 2026-11-26")
    (pfas,) = register(
        "Federal Register proposed rules this year by the EPA about PFAS OR PFOA", TODAY
    )
    assert controls(pfas.url)["conditions[term]"] == "PFAS | PFOA"
    assert controls(pfas.url)["conditions[type][]"] == "PRORULE"


def test_currency_codes_beside_quote_are_not_share_symbols() -> None:
    question = (
        "The current USD to EUR and USD to JPY exchange rates with the time of each quote, and "
        "the European Central Bank's euro reference rate for the US dollar"
    )
    assert finance_records(question, today=TODAY) == ()


def test_a_project_named_in_words_follows_the_repository_whose_name_holds_its_words() -> None:
    (search,) = releases(
        "The official documentation page and the current stable version of the Kubernetes "
        "Gateway API, with the link to that version's release notes",
        TODAY,
    )
    assert search.url.startswith("https://api.github.com/search/repositories?")
    assert search.follow is not None
    reading = (
        "GitHub repository search · 1126 matching\n\n"
        "emissary-ingress/emissary · open source Kubernetes-native API gateway · 4526 stars\n\n"
        "kubernetes-sigs/gateway-api · Repository for the next iteration of Ingress · 3058 stars"
    )
    release = search.follow(reading)
    assert release is not None
    assert release.url == "https://api.github.com/repos/kubernetes-sigs/gateway-api/releases/latest"
    # No repository's owner and name hold the words: nothing follows.
    assert search.follow(reading.replace("kubernetes-sigs/gateway-api", "example/other")) is None
