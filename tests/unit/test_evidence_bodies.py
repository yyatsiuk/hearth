"""Whose own page a result is, and which pages follow fresher ones (evidence_bodies.py)."""

from datetime import date

import pytest

from hearth.evidence_bodies import archived, asks_current, own_body, past_event, stale

TODAY = date(2026, 11, 26)


@pytest.mark.parametrize(
    ("url", "title", "question", "own"),
    [
        # The body named by its full name in the page's own site name.
        (
            "https://dor.wa.gov/taxes-rates/local",
            "Local sales & use tax | Washington Department of Revenue",
            "Seattle sales tax rate, Washington Department of Revenue local rates",
            True,
        ),
        # A government site for a government-set figure, without being named.
        ("https://dor.wa.gov/rates", "Rate table", "Seattle sales tax rate October 2026", True),
        # An acronym the question writes in capitals.
        ("https://www.cms.gov/fact-sheets/2026", "2026 premiums", "2026 Part B premium CMS", True),
        ("https://about.usps.com/holidays", "Holidays", "USPS holidays post offices closed", True),
        ("https://www.cdc.gov/covid/", "COVID", "CDC guidance how long to stay home", True),
        # A brand or institution named by its own domain name.
        ("https://www.medicare.gov/costs", "Costs", "2026 Medicare Part B premium", True),
        ("https://www.exploratorium.edu/hours", "Hours", "Exploratorium hours", True),
        # A third party whose domain spells a word of the question is not that body.
        ("https://sales.tax/updates", "Rate changes", "Seattle sales tax rate", False),
        ("https://www.medicare.tools/blog", "Part B", "2026 Medicare Part B premium", False),
        # A third party that only mentions the body in its own title.
        (
            "https://ubiehealth.com/cdc",
            "New CDC COVID Isolation Rules: Urgent 2026 Update",
            "CDC guidance how long to stay home",
            False,
        ),
        # A government page is not the body for a question that is not about its figures.
        ("https://www.nps.gov/goga/", "Golden Gate", "49ers next home game kickoff time", False),
        # An archive host is never the live body's page.
        ("https://archive.cdc.gov/covid/isolation", "Isolation | CDC", "CDC isolation", False),
    ],
)
def test_whose_own_page(url: str, title: str, question: str, own: bool) -> None:
    assert own_body(url, title, question) is own


def test_archives_are_recognized_by_host() -> None:
    assert archived("https://archive.cdc.gov/www_cdc_gov/coronavirus/")
    assert archived("https://web.archive.org/web/2024/https://www.cdc.gov/")
    assert not archived("https://www.cdc.gov/covid/")


def test_a_current_question_and_a_page_over_a_year_old() -> None:
    assert asks_current("latest PCE price index", TODAY)
    assert asks_current("next federal holiday post offices closed", TODAY)
    assert asks_current("USPS holidays 2026", TODAY)
    assert not asks_current("When was the Eiffel Tower built?", TODAY)
    assert stale("2023-05-11", TODAY) and stale("2024", TODAY)
    assert not stale("2025-12-17", TODAY) and not stale("", TODAY) and not stale("2026-03", TODAY)


def test_a_past_event_is_read_from_the_pages_own_opening_date() -> None:
    game = "# DOLPHINS VS. 49ERS\n\nSep\n\n20\n\nSeptember 20, 2026 - 1:25 pm (PT)\n\nBuy tickets"
    assert past_event(game, TODAY) == "September 20, 2026"
    upcoming = "# SEAHAWKS VS. 49ERS\n\nNovember 29, 2026 - 5:20 pm (PT)"
    assert past_event(upcoming, TODAY) is None
    # A publication stamp is not the event's date.
    schedule = "# 2026 schedule\n\nUpdated: September 9, 2026\n\nNext game: December 6, 2026"
    assert past_event(schedule, TODAY) is None
