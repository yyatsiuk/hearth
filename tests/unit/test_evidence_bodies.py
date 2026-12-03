"""Whose own page a result is, and which pages follow fresher ones (evidence_bodies.py)."""

from datetime import date

import pytest

from hearth.answers.evidence.bodies import (
    archived,
    asks_current,
    government_page,
    own_body,
    past_opening,
    stale,
)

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
        # A government site is not known to be the body that publishes the asked figure.
        ("https://dor.wa.gov/rates", "Rate table", "Seattle sales tax rate October 2026", False),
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
        # Two letters are too short for a name; an acronym for a thing names no body.
        ("https://www.ai.com/", "AI", "EU AI Act obligations for providers", False),
        ("https://www.etf.com/SOXX", "SOXX", "largest semiconductor ETF assets", False),
        ("https://www.vpn.com/guide", "Guide", "best VPN for travel 2026", False),
        # An archive host is never the live body's page.
        ("https://archive.cdc.gov/covid/isolation", "Isolation | CDC", "CDC isolation", False),
    ],
)
def test_whose_own_page(url: str, title: str, question: str, own: bool) -> None:
    assert own_body(url, title, question) is own


@pytest.mark.parametrize(
    ("url", "question", "marked"),
    [
        # A government site for a question about a figure or rule a government sets.
        ("https://dor.wa.gov/rates", "Seattle sales tax rate October 2026", True),
        # Not for a question that is not about such a figure.
        ("https://www.nps.gov/goga/", "49ers next home game kickoff time", False),
        ("https://archive.cdc.gov/covid/", "CDC isolation guidance", False),
        ("https://www.taxguide.com/wa", "Seattle sales tax rate October 2026", False),
    ],
)
def test_a_government_page_for_a_government_figure(url: str, question: str, marked: bool) -> None:
    assert government_page(url, question) is marked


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


def test_a_past_date_moves_a_page_only_when_it_is_an_events_own() -> None:
    # An event's own line: the date with a clock time.
    game = "# DOLPHINS VS. 49ERS\n\nSep\n\n20\n\nSeptember 20, 2026 - 1:25 pm (PT)\n\nBuy tickets"
    assert past_opening(game, TODAY) == ("September 20, 2026", True)
    # Last week's news dateline is said, but the page keeps its place.
    news = "# 49ers clinch a playoff spot\n\nNovember 19, 2026\n\nThe 49ers beat Seattle."
    assert past_opening(news, TODAY) == ("November 19, 2026", False)
    # A date two weeks or more before today is past whatever the line holds.
    older = "# Season review\n\nNovember 12, 2026\n\nThe season so far."
    assert past_opening(older, TODAY) == ("November 12, 2026", True)
    upcoming = "# SEAHAWKS VS. 49ERS\n\nNovember 29, 2026 - 5:20 pm (PT)"
    assert past_opening(upcoming, TODAY) is None
    # A publication stamp is not the page's own date.
    schedule = "# 2026 schedule\n\nUpdated: September 9, 2026\n\nNext game: December 6, 2026"
    assert past_opening(schedule, TODAY) is None


def test_joined_topic_words_do_not_name_the_publisher_of_a_recommendation() -> None:
    question = "What is the current HSC heart disease screening recommendation?"
    assert not own_body(
        "https://heartdisease.org/news/new-guidance", "New HSC guidelines", question
    )
    assert not own_body(
        "https://heartdisease.org/news/new-guidance",
        "New HSC guidelines",
        question.title().replace("Hsc", "HSC"),
    )
    assert own_body("https://harbormuseum.org/admission", "Visit", "harbor museum admission")
    assert own_body("https://harbor.dev/setup", "Setup", "Which steps does harbor.dev recommend?")
    assert own_body("https://heartdisease.org/news/", "Guidance", "What does heartdisease.org say?")
    # The country's domain and the definite article on the institution's own site.
    assert own_body("https://theharbormuseum.gr/visit", "Visit", "Harbor Museum admission price")
    assert not own_body(
        "https://harbormuseumtickets.gr/prices", "Tickets", "Harbor Museum admission price"
    )


def test_government_territories_and_the_question_about_a_tax_threshold() -> None:
    assert government_page("https://www.gov.uk/register", "UK VAT registration threshold")
    assert not own_body("https://vat.co.uk/threshold", "VAT", "UK VAT registration threshold")
    assert government_page("https://agency.go.jp/fees", "パスポート 10年 手数料")
    assert not government_page("https://agency.co.jp/fees", "パスポート 10年 手数料")
    assert own_body("https://metro.district.gov.br/hours", "Horários", "Metrô da Cidade horários")


def test_agency_acronym_or_signed_store_locator_requires_two_identity_clues() -> None:
    question = "What is the WRC recommendation?"
    assert own_body("https://waterresearchcouncil.org/wrc/recommendation", "Summary", question)
    assert not own_body("https://journal.org/wrc/recommendation", "Summary of WRC", question)
    assert not own_body("https://waterresearchcouncil.org/news/", "Summary of WRC", question)
    title = "水色堂 中央店 | 東京都 | 店舗【水色堂】"
    assert own_body("https://stores.mizuiro.example.org/21", title, "水色堂 中央店 営業時間")
    assert not own_body("https://listings.example.org/21", title, "水色堂 中央店 営業時間")
