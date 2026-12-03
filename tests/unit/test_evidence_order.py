"""The body's own page first; a live page before its archive (evidence.render)."""

from datetime import UTC, datetime, timedelta

from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

TEXT = (
    "Isolation guidance: stay home and away from others until symptoms improve overall and "
    "you have had no fever for at least 24 hours without fever-reducing medicine. "
)


def reply(question: str, listed: list[tuple[str, str, str]]) -> str:
    response = SearchResponse(
        query=question,
        results=tuple(SearchResult(title=title, url=url) for url, title, _ in listed),
    )
    docs = tuple(page(url, text=text) for url, _, text in listed)
    return render(response, docs, question, 4000, page_limit=len(docs))


def headers(text: str) -> list[str]:
    return [line for line in text.splitlines() if line[:1] == "[" and line[1:2].isdigit()]


def test_the_bodys_own_page_is_listed_first_whatever_its_rank() -> None:
    question = "CDC guidance how long to stay home with COVID-19 isolation"
    text = reply(
        question,
        [
            ("https://healthblog.example.com/covid", "COVID isolation explained", TEXT * 4),
            ("https://news.example.com/covid", "How long to stay home", TEXT * 3),
            ("https://www.cdc.gov/covid/isolation", "Isolation | COVID-19 | CDC", TEXT),
        ],
    )
    first = headers(text)[0]
    assert first.startswith("[3] ") and "publisher's own page" in first


def test_a_live_page_precedes_its_archived_copy() -> None:
    question = "CDC guidance how long to stay home with COVID-19 isolation"
    text = reply(
        question,
        [
            ("https://archive.cdc.gov/covid/isolation", "Isolation | CDC", TEXT * 4),
            ("https://www.cdc.gov/covid/isolation", "Isolation | COVID-19 | CDC", TEXT),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[2] ") and lines[-1].startswith("[1] ")
    assert "archived copy" in lines[-1] and "publisher's own page" not in lines[-1]


def test_an_old_page_follows_only_a_fresher_page_that_holds_the_terms() -> None:
    # A panel replay (shopping-laptop-return): a store's return policy page dated 2010 went
    # behind a snippet-only Q&A result of the same store. A snippet is not a fresher page.
    question = "current Luna ferry return policy for opened items"
    policy = (
        "Return policy: opened items can be returned within 15 days of purchase with a "
        "receipt. The Luna ferry return policy applies to every opened item. "
    )
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(
                title="Return policy", url="https://ferries.test/returns", published="2010-11-28"
            ),
            SearchResult(
                title="Return question",
                url="https://answers.test/questions/1",
                snippet="Luna ferry return policy for opened items: 15 days.",
                published="2026-10-01",
            ),
        ),
    )
    docs = (page("https://ferries.test/returns", text=policy * 2),)
    lines = headers(render(response, docs, question, 4000))
    assert lines[0].startswith("[1] ") and "over a year old" in lines[0]


def _policy_reply(second_date: str) -> list[str]:
    question = "current Luna ferry return policy for opened items"
    policy = (
        "Return policy: opened items can be returned within 15 days of purchase with a "
        "receipt. The Luna ferry return policy applies to every opened item. "
    )
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(
                title="Return policy", url="https://ferries.test/returns", published="2010-11-28"
            ),
            SearchResult(
                title="Return periods",
                url="https://partners.test/policy",
                published=second_date,
            ),
        ),
    )
    docs = (
        page("https://ferries.test/returns", text=policy * 3),
        page("https://partners.test/policy", text=policy),
    )
    return headers(render(response, docs, question, 4000))


def test_an_old_page_follows_a_page_whose_own_date_is_fresher() -> None:
    lines = _policy_reply("2026-10-01")
    assert lines[0].startswith("[2] ") and "over a year old" in lines[-1]


def test_an_undated_page_is_not_known_to_be_fresher() -> None:
    lines = _policy_reply("")
    assert lines[0].startswith("[1] ") and "over a year old" in lines[0]


def test_any_archived_copy_follows_the_live_pages() -> None:
    question = "how long to stay home with COVID isolation"
    text = reply(
        question,
        [
            (
                "https://web.archive.org/web/2023/https://healthblog.example.com/covid",
                "COVID",
                TEXT * 4,
            ),
            ("https://news.example.com/covid", "How long to stay home", TEXT),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[2] ") and "archived copy" in lines[-1]


def test_a_government_page_is_marked_as_one_and_keeps_its_rank_without_an_answer() -> None:
    # Seattle sales tax 2027 (review of 2026-11-26): a state page about recreation sales tax
    # requirements led above the pages holding the rates, marked as the publisher's own.
    question = "Washington boating rules for life jackets on paddleboards"
    guide = (
        "Life jackets: Washington boating rules require a life jacket on every paddleboard, "
        "and children under 13 must wear one at all times on paddleboards. "
    )
    text = reply(
        question,
        [
            ("https://paddleguide.example.com/wa", "Paddleboard life jacket rules", guide * 4),
            ("https://parks.wa.gov/boating/news", "New boating requirements", guide),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[1] ")
    assert "government page" in lines[1] and "publisher's own page" not in lines[1]


def test_a_government_page_that_states_the_asked_amount_goes_first() -> None:
    question = "Seattle sales tax rate 2027"
    text = reply(
        question,
        [
            (
                "https://salestaxguide.example.com/seattle",
                "Seattle sales tax",
                "The Seattle sales tax rate in 2027 is 10.55% combined. " * 4,
            ),
            (
                "https://dor.wa.gov/rates",
                "Rate table",
                "Seattle combined sales tax rate from January 1, 2027: 10.55%.",
            ),
        ],
    )
    first = headers(text)[0]
    assert first.startswith("[2] ") and "government page" in first


def _day(days_ago: int) -> str:
    when = datetime.now(UTC).date() - timedelta(days=days_ago)
    return f"{when:%B} {when.day}, {when.year}"


def test_last_weeks_news_keeps_its_place_and_a_past_game_moves() -> None:
    question = "49ers next home game kickoff time"
    game = f"# DOLPHINS VS. 49ERS\n\n{_day(3)} - 1:25 pm (PT)\n\n49ers home game kickoff. "
    news = (
        f"# 49ers next home game\n\n{_day(7)}\n\n"
        "The 49ers next home game kicks off Sunday at 5:20 pm against Seattle. "
    )
    text = reply(
        question,
        [
            ("https://stadium.example.com/game", "Dolphins vs. 49ers", game * 2),
            ("https://news.example.com/49ers", "49ers next home game", news),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[2] ") and f"opens with a past date ({_day(7)})" in lines[0]
    assert lines[-1].startswith("[1] ") and f"opens with a past date ({_day(3)})" in lines[-1]


def test_values_name_the_type_of_source_that_supplied_them() -> None:
    question = "What are the Harbor Museum opening hours on Sunday?"
    result = reply(
        question,
        [
            (
                "https://shops.test/directory/harbor",
                "Hours, Reviews & Directions",
                "Sunday opening hours: 10:00 to 16:00.",
            ),
            (
                "https://wire.test/news/weekend",
                "Weekend news",
                "Sunday opening hours at Harbor Museum are 09:00 to 12:00.",
            ),
            (
                "https://community.test/forum/visits",
                "Weekend visits",
                "Harbor Museum Sunday opening hours end at 17:00.",
            ),
            (
                "https://retail.test/shop/ticket",
                "Harbor Museum ticket",
                "Ticket for Harbor Museum: opening hours on Sunday are 12:00 to 19:00.",
            ),
            (
                "https://guide.test/harbor",
                "Harbor Museum",
                "Sunday opening hours are 07:00 to 15:00.",
            ),
            (
                "https://theharbormuseum.gr/visit",
                "Visit",
                "Sunday opening hours: 10:00 until 13:00.",
            ),
        ],
    )
    lines = headers(result)
    for number, kind in (
        (1, "aggregator"),
        (2, "news"),
        (3, "forum"),
        (4, "shop"),
        (5, "ownership unverified"),
    ):
        assert any(line.startswith(f"[{number}]") and kind in line for line in lines)
    assert "publisher's own page" in lines[0] and "ownership unverified" not in lines[0]


def test_vat_threshold_prefers_the_government_reading_that_states_the_amount() -> None:
    text = reply(
        "UK VAT registration threshold",
        [
            (
                "https://guide.test/blog/vat",
                "Registration threshold",
                "UK VAT registration threshold of £91,000." * 3,
            ),
            (
                "https://www.gov.uk/threshold",
                "How VAT works",
                "Register for VAT when UK taxable turnover exceeds £90,000.",
            ),
        ],
    )
    assert headers(text)[0].startswith("[2]") and "£90,000" in text


def test_a_recovered_read_names_its_actual_publisher() -> None:
    query = "Harbor Museum general admission price"
    url = "https://theharbormuseum.gr/en/visit"
    listing = SearchResult(title="Visit", url=url)
    response = SearchResponse(query=query, results=(listing,))
    reading = page(url, text="The general admission price for the museum is €20.")
    archive = "https://web.archive.org/web/20261118081835/" + url
    for landed, own in ((archive, True), ("https://tourtickets.test/booking", False)):
        redirected = reading.model_copy(update={"final_url": landed})
        [head] = headers(render(response, (redirected,), query, 900))
        assert ("publisher's own page" in head) is own
        assert ("archived copy" in head) is own


def test_directory_values_keep_the_label_in_the_questions_own_language() -> None:
    for question, reading in (
        ("Harbor Museum address phone", "Address: 15 Pier Road. Phone: 555-0100."),
        ("Hafenmuseum Öffnungszeiten Feiertage", "Öffnungszeiten an Feiertagen: 10:00 bis 16:00."),
    ):
        [head] = headers(
            reply(question, [("https://index.test/directory/visit", "Visit", reading)])
        )
        assert "aggregator listing" in head


def test_open_source_question_does_not_request_business_hours() -> None:
    [head] = headers(
        reply(
            "What powers the open source editor?",
            [
                (
                    "https://editor.test/engine",
                    "Engine",
                    "The open source editor uses the Rill engine.",
                ),
            ],
        )
    )
    assert "ownership unverified" not in head
