"""A publisher's record named by the question is shown whole when small (evidence.render)."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.official import PRIMARY_MARK
from hearth.answers.evidence.record_text import (
    RECORD_CHARS,
    record_excerpt,
    record_focus,
    record_text,
)
from hearth.answers.records.finance_records import record_title
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUOTE = "https://www.nasdaq.com/market-activity/stocks/msft"
REPORT = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=NVDA"
OTHER = "https://stocks.example.com/msft"


def quote_record() -> str:
    return "\n\n".join(
        [
            "# Microsoft Corporation Common Stock (MSFT) · Nasdaq quote",
            "Last sale: $489.93 · change -6.20 (-1.25%)",
            "Previous Close: $496.13",
            "Market Cap: 3,638,315,496,861",
            "52 Week High/Low: $559.15/$349.2",
            "Not in Nasdaq's summary record: P/E ratio, forward P/E, EPS.",
        ]
    )


def insider_report(rows: int) -> str:
    head = [
        "# SEC insider transactions · NVIDIA CORP",
        "",
        f"NVIDIA CORP · {rows} transactions, newest first",
        "",
        "| Date | Owner | Form | Type | Shares |",
        "|---|---|---|---|---|",
    ]
    body = [
        f"| 2026-11-{28 - i % 28:02d} | Owner number {i} | 4 | S sale | {1000 + i:,} |"
        for i in range(rows)
    ]
    return "\n".join(head + body)


def reply(
    record_url: str,
    record_text: str,
    question: str,
    max_chars: int,
    other_text: str = "Microsoft shares trade near $490 with a market cap of $3.6 trillion. " * 80,
) -> str:
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(title=PRIMARY_MARK + record_title(record_url), url=record_url),
            SearchResult(title="MSFT stock analysis", url=OTHER),
        ),
    )
    docs = (page(record_url, text=record_text), page(OTHER, text=other_text))
    return render(response, docs, question, max_chars)


def test_a_small_record_is_shown_whole_and_first() -> None:
    text = reply(QUOTE, quote_record(), "MSFT stock price, market cap and P/E today", 5000)
    for line in quote_record().split("\n\n")[1:]:
        assert line in text
    assert text.index("[1] ") < text.index("[2] ")


def test_a_long_record_keeps_its_first_rows_and_counts_the_rest() -> None:
    report = insider_report(60)
    other = "NVDA insider transactions in the last 90 days: directors sold shares in sales. " * 40
    text = reply(REPORT, report, "Insider transactions at NVDA in the last 90 days", 4000, other)
    assert "| Date | Owner | Form | Type | Shares |" in text
    assert "Owner number 0 |" in text and "Owner number 59 |" not in text
    assert "more rows of this record left out" in text
    # The other source still gets the rest of the budget.
    assert "[2] " in text and len(text) <= 4000


def test_an_excerpt_names_exactly_the_rows_it_leaves_out() -> None:
    report = insider_report(60)
    excerpt = record_excerpt(report, RECORD_CHARS)
    assert len(excerpt) <= RECORD_CHARS
    kept = sum(line.startswith("| 2026-") for line in excerpt.splitlines())
    assert f"[… {60 - kept} more rows of this record left out …]" in excerpt
    assert record_excerpt(quote_record(), RECORD_CHARS) == quote_record()


def forecast_record() -> str:
    names = ["Tonight", "Thanksgiving Day", "Thursday Night", "Friday", "Friday Night"]
    names += ["Saturday", "Saturday Night", "Sunday", "Sunday Night", "Monday", "Monday Night"]
    periods = [f"**{name}** (2026-11-2x): Mostly cloudy, a high near 3{i}. " * 4 for i, name in
               enumerate(names)]  # fmt: skip
    head = [
        "# NWS forecast near Truckee, CA",
        "NWS forecast office REV · grid 30,98",
        "National Weather Service · point 39.3505,-120.1939 · forecast issued 2026-11-26T14:02",
    ]
    return "\n\n".join([*head, *periods])


def test_a_long_forecast_keeps_its_issue_time_and_the_asked_day() -> None:
    url = "https://api.weather.gov/points/39.3505,-120.1939"
    title = "NWS's own point forecast · Truckee, CA · Saturday"
    question = "weather forecast for Truckee, CA on Saturday"
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(title=PRIMARY_MARK + title, url=url),
            SearchResult(title="Truckee weather", url=OTHER),
        ),
    )
    docs = (page(url, text=forecast_record()), page(OTHER, text="Truckee snow. " * 300))
    text = render(response, docs, question, 3000)
    assert "forecast issued 2026-11-26T14:02" in text
    assert "**Saturday** (" in text and "**Saturday Night** (" in text
    # Days the question did not ask for give their room to the rest of the reply.
    assert "**Tonight** (" not in text and "**Monday** (" not in text
    assert "more parts of this record left out" in text
    assert text.index("[1] ") < text.index("[2] ")


def test_a_long_label_keeps_the_paragraphs_on_the_asked_drug_class_not_the_publishers_name() -> (
    None
):
    url = "https://api.fda.gov/drug/label.json?search=x&sort=effective_time%3Adesc&limit=1"
    title = "openFDA's own current label, the maker's newest by effective date · apixaban"
    filler = [
        f"**Clinical studies**: apixaban trial {i} enrolled patients. " * 8 for i in range(30)
    ]
    label = "\n\n".join(
        [
            "# ELIQUIS · E.R. Squibb & Sons",
            "openFDA drug label · effective 2026-08-17 · version 39",
            "**Adverse reactions**: To report adverse reactions contact FDA at 1-800-FDA-1088. "
            * 3,
            "**Boxed warning**: concomitant use of NSAIDs increases the risk of hematoma.",
            *filler,
            "**Drug interactions**: chronic NSAID use increases the risk of bleeding.",
        ]
    )
    result = SearchResult(title=PRIMARY_MARK + title, url=url)
    text = record_text(result, label, 1500, "FDA label for apixaban: does it warn about NSAIDs")
    assert "effective 2026-08-17" in text and "NSAIDs increases" in text and "NSAID use" in text
    assert "1-800-FDA-1088" not in text and "more parts of this record left out" in text


def test_a_section_the_question_names_keeps_its_paragraph_beside_the_dosage() -> None:
    paragraphs = [
        "# Sertraline Hydrochloride · Example Labeler",
        "openFDA drug label · Generic name: SERTRALINE HYDROCHLORIDE · effective 2026-11-05",
        "**Boxed warning**: WARNING: SUICIDAL THOUGHTS AND BEHAVIORS in young adult patients.",
        *[f"**Dosage and administration**: MDD adults starting dose {i}. " * 6 for i in range(4)],
        *[f"**Warnings and precautions**: see Boxed Warning ({i})." * 5 for i in range(12)],
    ]  # fmt: skip
    question = "FDA label sertraline starting dose adults MDD and boxed warning"
    naming = "openFDA's own current label, the maker's newest by effective date"
    text = record_focus("\n\n".join(paragraphs), 1500, question, naming)
    assert (
        "**Boxed warning**: WARNING: SUICIDAL" in text and "**Dosage and administration**" in text
    )


def test_a_metro_table_travels_with_its_heading_and_the_date_line_stays() -> None:
    def metro(name: str, price: str) -> str:
        return (
            f"### {name}\n\n|  | Regular | Diesel |\n| --- | --- | --- |\n"
            f"| Current Avg. | {price} | $6.43 |\n| Yesterday Avg. | {price} | $6.45 |"
        )

    page = "\n\n".join(
        [
            "# AAA Nevada gas prices",
            "Today's AAA Nevada Avg. $4.6228",
            "## Nevada metro average prices",
            *[metro(f"Town {i}", f"$4.{i:02d}") for i in range(20)],
            metro("Reno", "$4.7725"),
            "Price as of 11/26/26",
        ]
    )
    question = "Is regular gasoline cheaper in the Reno metro area? Average prices from AAA"
    text = record_focus(page, 900, question, "AAA's own state gas price averages")
    assert "Price as of 11/26/26" in text and "### Reno" in text and "$4.7725" in text
    assert "Town 3" not in text
