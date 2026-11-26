"""A publisher's record named by the question is shown whole when small (evidence.render)."""

from hearth.evidence import render
from hearth.evidence_official import PRIMARY_MARK
from hearth.evidence_records import RECORD_CHARS, record_excerpt
from hearth.finance_records import record_title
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
