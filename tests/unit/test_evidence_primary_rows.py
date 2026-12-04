"""Source authority, structured context and disagreement in the whole-reply budget."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page


def test_named_rows_keep_the_unit_caption_and_leave_out_sibling_rows() -> None:
    question = "How many company-operated stores were open in North Region and East Region?"
    results = (
        SearchResult(title="[Primary source] Annual report", url="https://publish.test/report"),
        SearchResult(title="Retail coverage", url="https://review.test/stores"),
    )
    table = (
        "## Company-operated stores\n\n"
        "Figures in thousands\n\n"
        "| Region | Stores open |\n| --- | --- |\n"
        "| North Region | 17 |\n| Central Region | 94 |\n| East Region | 12 |"
    )
    docs = (page(results[0].url, text=table), page(results[1].url, text="Retail sector news."))
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    assert "Figures in thousands" in text and "| Stores open |" in text
    assert "| North Region | 17 |" in text and "| East Region | 12 |" in text
    assert "| Central Region |" not in text
    assert len(text) <= 1000


def test_quantified_prose_and_rows_both_survive_multi_source_selection() -> None:
    question = "Total revenue, cloud revenue and GAAP gross margin"
    results = tuple(
        SearchResult(title="Quarterly report", url=f"https://{host}.test/report")
        for host in ("issuer", "news")
    )
    table = (
        "## Quarterly report\n\n"
        "Cloud revenue was $7 million.\n\n"
        "Amounts in millions\n\n"
        "| Metric | Amount |\n| --- | --- |\n"
        "| Total revenue | $15 |\n| GAAP gross margin | 43% |"
    )
    docs = (page(results[0].url, text=table), page(results[1].url, text="Market commentary."))
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    assert all(s in text for s in ("Cloud revenue was $7 million", "Amounts in millions", "43%"))


@pytest.mark.parametrize(
    ("title", "publisher"),
    [("Dividend notice", "silverspring.test"), ("[Primary source] Filing", "filings.test")],
)
def test_primary_passage_precedes_aggregator_with_both_dated_figures(
    title: str, publisher: str
) -> None:
    question = "What is the latest quarterly dividend per share for Silver Spring?"
    results = (
        SearchResult(
            title="Silver Spring quarterly dividend amount",
            url="https://market.test/news",
            published="2026-09-02",
        ),
        SearchResult(title=title, url=f"https://news.{publisher}/record", published="2026-10-01"),
    )
    docs = (
        page(
            results[0].url, text="Silver Spring declared a quarterly dividend of $0.45 per share."
        ),
        page(results[1].url, text="The board declared a quarterly dividend of $0.55 per share."),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    assert text.index(f"https://news.{publisher}/record") < text.index("https://market.test/news")
    note = next(line for line in text.splitlines() if line.startswith("Sources differ"))
    assert all(value in note for value in ("$0.45", "2026-09-02", "$0.55", "2026-10-01"))


@pytest.mark.parametrize(
    ("status", "reason"), [(None, "outside page limit"), ("blocked", "blocked")]
)
def test_unread_publisher_is_named_beside_the_aggregator_figure(
    status: str | None, reason: str
) -> None:
    question = "What is the quarterly dividend per share for Silver Spring?"
    results = (
        SearchResult(title="Market summary", url="https://market.test/news"),
        SearchResult(title="Dividend notice", url="https://silverspring.test/dividend"),
    )
    quote = "Silver Spring declared a quarterly dividend of $0.45 per share."
    docs = (page(results[0].url, text=quote),)
    if status:
        docs += (page(results[1].url).model_copy(update={"status": status}),)
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    after = text.split(quote, 1)[1].splitlines()[1]
    assert all(part in after for part in ("Primary", reason, results[1].url))


def test_primary_boilerplate_does_not_displace_the_figure() -> None:
    question = "What is the quarterly dividend per share for Silver Spring?"
    results = (
        SearchResult(title="Silver Spring", url="https://silverspring.test/investors"),
        SearchResult(title="Market summary", url="https://market.test/news"),
    )
    docs = (
        page(results[0].url, text="Investors can read the quarterly dividend per share here."),
        page(
            results[1].url, text="Silver Spring declared a quarterly dividend of $0.45 per share."
        ),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    assert "$0.45" in text
    assert results[0].url not in text or text.index(results[1].url) < text.index(results[0].url)


def test_dated_dividend_excludes_an_annualized_total_and_a_different_year() -> None:
    question = "What quarterly dividend per share did Silver Spring announce on May 2, 2025?"
    results = (
        SearchResult(
            title="Board notice",
            url="https://silverspring.test/dividend",
            published="2025-05-02",
        ),
        SearchResult(
            title="Dividend history",
            url="https://market.test/dividend",
            published="2026-05-02",
            snippet="Silver Spring declared a quarterly dividend of $0.65 per share.",
        ),
        SearchResult(
            title="Annual total",
            url="https://news.test/dividend",
            snippet="Silver Spring pays an annualized dividend of $2.40 per share.",
        ),
    )
    docs = (
        page(results[0].url, text="The board declared a quarterly dividend of $0.55 per share."),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    assert "$0.55" in text
    assert "Sources differ" not in text


def test_bag_fee_conflicts_keep_season_and_first_bag_separate() -> None:
    question = "Silver Spring domestic first checked bag fee off-peak and peak"
    results = (
        SearchResult(title="Fare guide", url="https://market.test/fees", published="2025-02-01"),
        SearchResult(title="Bag fees", url="https://silverspring.test/fees"),
    )
    docs = (
        page(
            results[0].url,
            text="The first checked bag costs $45 off-peak and $49 peak.",
        ),
        page(
            results[1].url,
            text=(
                "# Domestic baggage\n\nAs of March 1, 2025\n\n"
                "| Fare | Off-peak | Peak |\n| --- | --- | --- |\n"
                "| Standard | 1st bag: $50<br>2nd bag: $70 | 1st bag: $55<br>2nd bag: $75 |"
            ),
        ),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1000)
    notes = [line for line in text.splitlines() if line.startswith("Sources differ")]
    assert len(notes) == 2
    assert all(v in notes[0] for v in ("off-peak", "$45", "$50", "2025-02-01", "2025-03-01"))
    assert all(v in notes[1] for v in ("(peak)", "$49", "$55"))
    assert not any("$70" in line or "$75" in line for line in notes)
    assert len(text) <= 1000


def test_price_card_preserves_the_requested_monthly_price_and_promotion() -> None:
    question = "What is Silver Spring Bronze plan pricing per seat billed monthly?"
    results = (
        SearchResult(title="Pricing review", url="https://market.test/prices"),
        SearchResult(title="Plans and pricing", url="https://silverspring.test/prices"),
    )
    docs = (
        page(
            results[0].url,
            text=(
                "| Plan | Price (annual / monthly per seat) |\n| --- | --- |\n| Bronze | $7 / $9 |"
            ),
        ),
        page(
            results[1].url,
            text=(
                "# Choose a plan\n\n"
                "Bronze\n\nAccess for small teams\n\n50% off for 3 months\n\n"
                "$10$5USD\n\nper seat when billed monthly\n\n"
                "Silver\n\nAccess for large teams\n\n50% off for 3 months\n\n"
                "$20$10USD\n\nper seat when billed monthly"
            ),
        ),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1200)
    assert text.index(results[1].url) < text.index(results[0].url)
    assert "Bronze\n\nAccess for small teams\n\n50% off" in text
    assert "$10$5USD" in text and "per seat when billed monthly" in text
    note = next(line for line in text.splitlines() if line.startswith("Sources differ"))
    assert "$9 " in note and "$10 " in note
    assert "$7 " not in note and "$5 " not in note


def test_top_holdings_compare_the_same_ticker_with_each_tables_date() -> None:
    question = "Copper Finch top 2 holdings as a percentage of fund net assets"
    results = (
        SearchResult(title="Fund holdings", url="https://market.test/holdings"),
        SearchResult(title="Fund composition", url="https://copperfinch.test/fund"),
    )
    docs = (
        page(
            results[0].url,
            text=(
                "# Top 5 holdings\n\nUpdated October 3, 2025\n\nFilter results\n\n"
                "| No. | Symbol | Name | Weight% |\n| --- | --- | --- | --- |\n"
                "| 1 | ALP | Alpine Industries | 7.70% |\n"
                "| 2 | BET | High Bank | 5.50% |\n"
                "| 3 | GEM | Gem Technologies | 5.25% |\n"
                "| 4 | DEL | Delta International | 5.12% |\n"
                "| 5 | PLC | Plains Holdings Corporation | 5.01% |"
            ),
        ),
        page(
            results[1].url,
            text=(
                "# Holding details\n\nAs of October 2, 2025\n\n"
                "| Ticker | Holdings | % of fund |\n| --- | --- | --- |\n"
                "| ALP | Alpine Industries | 7.69% |\n"
                "| BET | High Bank | 5.50% |"
            ),
        ),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1200)
    line = next(s for s in text.splitlines() if s.startswith("Sources differ"))
    assert all(part in line for part in ("ALP", "7.69%", "7.7%", "2025-10-02", "2025-10-03"))
    assert text.index(results[1].url) < text.index(results[0].url)
    assert "Plains Holdings Corporation" not in text
    assert len(text) <= 1200


def test_conflicting_dividends_take_room_before_a_link_to_the_unread_appendix() -> None:
    question = "What is the quarterly dividend per share for Cedar Press?"
    appendix = "https://cedar.test/appendix.pdf"
    results = (
        SearchResult(title="Dividend notice", url="https://cedar.test/notice"),
        SearchResult(title="Dividend bulletin", url="https://gazette.test/bulletin"),
        SearchResult(title="Appendix", url=appendix),
    )
    docs = (
        page(
            results[0].url,
            text="The board declared a quarterly dividend of $0.45 per share.",
            links=(appendix,),
        ),
        page(results[1].url, text="Cedar Press declared a quarterly dividend of $0.55 per share."),
    )
    response = SearchResponse(query=question, results=results)
    lead = f"Full document linked by [1] (unread): {appendix}"

    tight = render(response, docs, question, 1000)
    summary = next(line for line in tight.splitlines() if line.startswith("Sources differ"))
    assert "$0.45" in summary and "$0.55" in summary
    assert lead not in tight
    assert lead in render(response, docs, question, 1200)
