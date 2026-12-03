"""Nasdaq quote and earnings records and the SEC insider report, on small synthetic payloads.

The payload shapes copy the publishers' answers of 2026-11-26 (field names, nesting, value
formats); the parsers validate them with pydantic, so a fake missing a field fails here too.
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import insiders, official
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.adapters.official_urls import target
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate

STAMP = datetime(2026, 11, 26, 17, 57, tzinfo=UTC)
QUOTE = "https://www.nasdaq.com/market-activity/stocks/cost"
INFO = "https://api.nasdaq.com/api/quote/COST/info?assetclass=stocks"
SUMMARY = "https://api.nasdaq.com/api/quote/COST/summary?assetclass=stocks"
OWN = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=0001045810"


def raw(url: str, body: object) -> RawResource:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return RawResource(url, url, 200, {}, data, STAMP)


def envelope(data: object) -> dict[str, object]:
    return {"data": data, "message": None, "status": {"rCode": 200, "bCodeMessage": None}}


def info(symbol: str = "COST") -> dict[str, object]:
    return envelope(
        {
            "symbol": symbol,
            "companyName": "Costco Wholesale Corporation Common Stock",
            "exchange": "NASDAQ-GS",
            "primaryData": {
                "lastSalePrice": "$1,086.81",
                "netChange": "-4.90",
                "percentageChange": "-0.45%",
                "lastTradeTimestamp": "Nov 25, 2026",
                "isRealTime": False,
                "volume": "2,702,816.498546",
            },
            "secondaryData": None,
            "marketStatus": "Closed",
            "notifications": [
                {
                    "headline": "UPCOMING EVENTS",
                    "eventTypes": [
                        {"message": "Earnings Date : Dec 10, 2026", "eventName": "Earnings Date"}
                    ],
                }
            ],
        }
    )


def labelled(**values: tuple[str, str]) -> dict[str, dict[str, str]]:
    return {key: {"label": label, "value": value} for key, (label, value) in values.items()}


def summary(**extra: tuple[str, str]) -> dict[str, object]:
    return envelope(
        {
            "symbol": "COST",
            "summaryData": labelled(
                Exchange=("Exchange", "NASDAQ-GS"),
                Sector=("Sector", "Consumer Discretionary"),
                TodayHighLow=("Today's High/Low", "N/A"),
                ShareVolume=("Share Volume", "2,702,816.498546"),
                FiftTwoWeekHighLow=("52 Week High/Low", "$1123.6699/$844.06"),
                MarketCap=("Market Cap", "481,597,407,787"),
                AnnualizedDividend=("Annualized Dividend", "$5.88"),
                Yield=("Current Yield", "0.54%"),
                **extra,
            ),
        }
    )


def quote_markdown(*bodies: object) -> str:
    urls = (INFO, SUMMARY)
    resources = tuple(raw(url, body) for url, body in zip(urls, bodies, strict=False))
    return official.parse(QUOTE, resources, ScrapeOptions()).markdown


@pytest.mark.parametrize(
    ("url", "kind", "endpoint"),
    [
        (QUOTE, "nasdaq_quote", INFO),
        (
            "https://www.nasdaq.com/market-activity/etf/spy",
            "nasdaq_quote",
            "https://api.nasdaq.com/api/quote/SPY/info?assetclass=etf",
        ),
        (
            "https://www.nasdaq.com/market-activity/funds-and-etfs/qqq/",
            "nasdaq_quote",
            "https://api.nasdaq.com/api/quote/QQQ/info?assetclass=etf",
        ),
        (
            "https://www.nasdaq.com/market-activity/earnings",
            "nasdaq_earnings",
            "https://api.nasdaq.com/api/calendar/earnings",
        ),
        (
            "https://www.nasdaq.com/market-activity/earnings?date=2026-12-01",
            "nasdaq_earnings",
            "https://api.nasdaq.com/api/calendar/earnings?date=2026-12-01",
        ),
        (OWN, "sec_insiders", OWN),
        (
            "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=1045810&type=&dateb=&owner=include&start=80",
            "sec_insiders",
            "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=0001045810&type=&dateb=&owner=include&start=80",
        ),
        (
            "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=nvda",
            "sec_insiders_ticker",
            "https://www.sec.gov/files/company_tickers.json",
        ),
    ],
)
def test_finance_pages_map_to_the_publisher_record(url: str, kind: str, endpoint: str) -> None:
    record = target(url)
    assert record is not None and (record.kind, record.endpoint) == (kind, endpoint)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nasdaq.com/market-activity/stocks/cost/earnings",
        "https://www.nasdaq.com/market-activity/stocks/cost?x=1",
        "https://www.nasdaq.com/market-activity/earnings?date=2026-02-30",
        "https://www.nasdaq.com/market-activity/earnings?date=tomorrow",
        "https://api.nasdaq.com/api/quote/COST/summary?assetclass=stocks",
        "https://www.sec.gov/cgi-bin/own-disp?action=getowner&CIK=0001696841",
        "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=0001045810&sortid=filings-ASC",
        "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=NVDA&start=80",
    ],
)
def test_other_views_keep_their_page_reading(url: str) -> None:
    assert target(url) is None


def test_quote_keeps_the_publishers_labels_and_names_what_it_lacks() -> None:
    text = quote_markdown(info(), summary())
    lines = text.split("\n\n")
    assert lines[0] == "# Costco Wholesale Corporation Common Stock (COST) · Nasdaq quote"
    assert lines[1].startswith("As of Nov 25, 2026 (last trade) · market closed")
    assert lines[2] == "Last sale: $1,086.81 · change -4.90 (-0.45%)"
    assert "Market Cap: 481,597,407,787" in lines
    assert "Annualized Dividend: $5.88 · Current Yield: 0.54%" in lines
    assert "52 Week High/Low: $1123.6699/$844.06" in lines
    assert "Exchange: NASDAQ-GS · Sector: Consumer Discretionary" in lines
    assert "Earnings date: Dec 10, 2026" in lines
    assert "Today's High/Low" not in text  # N/A is not a value
    assert "Not in Nasdaq's summary record: P/E ratio, forward P/E, EPS." in lines


def test_quote_shows_valuation_fields_when_the_record_has_them() -> None:
    text = quote_markdown(
        info(),
        summary(
            PERatio=("P/E Ratio", "35.2"),
            ForwardPE1Yr=("Forward P/E 1 Yr.", "31.9"),
            EarningsPerShare=("Earnings Per Share(EPS)", "$14.20"),
        ),
    )
    assert "P/E Ratio: 35.2 · Forward P/E 1 Yr.: 31.9 · Earnings Per Share(EPS): $14.20" in text
    assert "Not in Nasdaq's summary record" not in text


def test_quote_without_its_summary_keeps_the_last_sale() -> None:
    text = quote_markdown(info())
    assert "Last sale: $1,086.81" in text and "summary record" in text and "Market Cap" not in text


@pytest.mark.parametrize(
    "body",
    [
        info("WMT"),
        {"data": None, "message": None, "status": {"rCode": 400, "bCodeMessage": []}},
        envelope({"symbol": "COST"}),
    ],
)
def test_quote_for_another_or_no_symbol_is_not_a_record(body: object) -> None:
    with pytest.raises(ValueError, match="incomplete"):
        quote_markdown(body, summary())


async def test_quote_reads_info_then_summary_with_a_plain_request(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.method == "GET" and url in {INFO, SUMMARY}
        assert request.headers["User-Agent"].startswith("hearth/")
        assert "@" not in request.headers["User-Agent"]
        assert not {"cookie", "authorization"} & {h.lower() for h in request.headers}
        seen.append(url)
        return httpx.Response(200, json=info() if url == INFO else summary())

    async def no_browser(url: str) -> RawResource:
        raise AssertionError(url)

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(handler)) as direct:
        ctx = FetchContext(QUOTE, direct, gate, no_browser, Settings(), time.monotonic() + 10)
        capture = await fetch(ctx, ScrapeOptions())
    assert capture and seen == [INFO, SUMMARY]
    capture.save(tmp_path)
    doc = AdapterCapture.load(tmp_path).parse(ScrapeOptions())
    assert doc.tier == "adapter" and "Market Cap: 481,597,407,787" in doc.markdown
    assert doc.meta["record_ttl_s"] == "60"  # a cached price answers for a minute at most


def calendar_row(symbol: str, cap: str, when: str = "time-after-hours") -> dict[str, str]:
    return {
        "lastYearRptDt": "12/02/2025",
        "lastYearEPS": "($0.28)",
        "time": when,
        "symbol": symbol,
        "name": f"{symbol} Holdings, Inc. ",
        "marketCap": cap,
        "fiscalQuarterEnding": "Oct/2026",
        "epsForecast": "$0.79",
        "noOfEsts": "12",
    }


HEADERS = {
    "time": "Time",
    "symbol": "Symbol",
    "name": "Company Name",
    "marketCap": "Market Cap",
    "fiscalQuarterEnding": "Fiscal Quarter Ending",
    "epsForecast": "Consensus EPS* Forecast",
    "noOfEsts": "# of Ests",
    "lastYearRptDt": "Last Year's Report Date",
    "lastYearEPS": "Last year's EPS*",
}


def calendar_markdown(rows: list[dict[str, str]], as_of: str = "Tue, Dec 1, 2026") -> str:
    url = "https://www.nasdaq.com/market-activity/earnings?date=2026-12-01"
    record = target(url)
    assert record is not None
    body = envelope({"asOf": as_of, "headers": HEADERS, "rows": rows})
    return official.parse(url, (raw(record.endpoint, body),), ScrapeOptions()).markdown


def test_calendar_sorts_by_market_cap_and_states_count_and_record_date() -> None:
    text = calendar_markdown(
        [
            calendar_row("OKTA", "$34,635,522,000"),
            calendar_row("NONE", "N/A", "time-not-supplied"),
            calendar_row("MRVL", "$115,373,736,000", "time-pre-market"),
        ]
    )
    assert "record date 2026-12-01 (Tue, Dec 1, 2026) · 3 companies" in text
    assert "sorted by market cap, largest first" in text
    order = [text.index(f"| {s} |") for s in ("MRVL", "OKTA", "NONE")]
    assert order == sorted(order)
    assert "| before open | MRVL | MRVL Holdings, Inc. | $115,373,736,000 | Oct/2026 |" in text
    assert "| not supplied | NONE |" in text and "($0.28)" in text
    assert "left out" not in text


def test_calendar_over_budget_keeps_the_largest_and_counts_the_rest() -> None:
    rows = [calendar_row(f"S{i:03d}", f"${(i + 1) * 1_000_000_000:,}") for i in range(300)]
    text = calendar_markdown(rows)
    assert "| S299 |" in text and "| S000 |" not in text
    shown = text.count("| after close |")
    assert 30 < shown < 300
    assert f"Showing the {shown} largest of 300 companies; {300 - shown} with smaller" in text
    assert "Additional fields omitted" not in text


def test_calendar_for_another_day_is_not_this_record() -> None:
    with pytest.raises(ValueError, match="incomplete"):
        calendar_markdown([calendar_row("MRVL", "$1")], as_of="Wed, Dec 2, 2026")


def test_empty_day_is_an_answer() -> None:
    assert "lists no earnings reports" in calendar_markdown([])


OWNERS = [
    ("0001696841", "Teter Tim", "officer: SVP, General Counsel and Sec"),
    ("0001199039", "STEVENS MARK A", "director"),
    ("0001197649", "HUANG JEN HSUN", "director, officer: President and CEO"),
]


def own_row(
    day: str, owner: str, filer: str, kind: str, shares: str, owned: str, form: str = "4"
) -> str:
    accession = f"{filer}-26-000016"
    link = f"/Archives/edgar/data/0001045810/{accession.replace('-', '')}/{accession}-index.htm"
    cells = [
        "D" if kind[0] in "SFGD" else "A",
        day,
        "&nbsp;",
        owner,
        f'<a href="{link}">{form}</a>',
        kind,
        "--I",
        shares,
        f" {owned}",
        "1",
        "",
        "Common Stock",
    ]
    return '<tr valign="top">' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


HEAD = (
    "Acquistion or Disposition",
    "Transaction Date",
    "Deemed Execution Date",
    "Reporting Owner",
    "Form",
    "Transaction Type",
    "Direct or Indirect Ownership",
    "Number of Securities Transacted",
    "Number of Securities Owned",
    "Line Number",
    "Owner CIK",
    "Security Name",
)


def own_page(rows: list[str], cik: str = "0001045810", paged: bool = True) -> bytes:
    owners = "".join(
        f'<tr><td><a href="/cgi-bin/own-disp?action=getowner&amp;CIK={c}">{n}</a></td>'
        f"<td>{c}</td><td>2012-09-19</td><td>{r}</td></tr>"
        for c, n, r in OWNERS
    )
    nxt = (
        '<form><input type="button" value="Next 80" onClick="parent.location=\''
        "/cgi-bin/own-disp?action=getissuer&amp;CIK=0001045810&amp;type=&amp;dateb="
        "&amp;owner=include&amp;start=80'\"></form>"
    )
    page = (
        "<html><head><title>Ownership Information: NVIDIA CORP</title></head><body>"
        f"<table><tr><td><b>NVIDIA CORP (<a href='x'>{cik}</a>)</b></td></tr>"
        "<tr><td><table><tr><td>Owner</td><td>Filings</td><td>Transaction Date</td>"
        f"<td>Type of Owner</td></tr>{owners}</table></td></tr></table>"
        "<b>Items 1 - 80</b>"
        '<table id="transaction-report"><tr>'
        + "".join(f"<th>{h}</th>" for h in HEAD)
        + "</tr>"
        + "".join(rows)
        + "</table>"
        + (nxt if paged else "")
        + "</body></html>"
    )
    return page.encode()


def own_markdown(body: bytes, url: str = OWN) -> str:
    record = target(url)
    assert record is not None
    return official.parse(url, (raw(record.endpoint, body),), ScrapeOptions()).markdown


def test_insider_report_lists_transactions_newest_first_with_owner_relationship() -> None:
    text = own_markdown(
        own_page(
            [
                own_row("2026-08-24", "STEVENS MARK A", "0001199039", "G-Gift", "500.0000", "9000"),
                own_row(
                    "2026-11-19", "Teter Timothy S.", "0001696841", "S-Sale", "1434", "2686226"
                ),
                own_row(
                    "2026-11-19", "Teter Timothy S.", "0001696841", "S-Sale", "4217", "2682009"
                ),
                own_row("2026-09-02", "HUANG JEN HSUN", "0001197649", "F-InKind", "12.5", "1"),
                own_row("2026-06-01", "HUANG JEN HSUN", "0001197649", "A-Award", "7", "8", "4/A"),
            ]
        )
    )
    rows = [line for line in text.splitlines() if line.startswith("| 2026-")]
    assert [row.split(" | ")[0] for row in rows] == [
        "| 2026-11-19",
        "| 2026-09-02",
        "| 2026-08-24",
        "| 2026-06-01",
    ]
    # Same filing, owner, day and type: one row, every line's shares kept.
    assert "Teter Timothy S. | officer: SVP, General Counsel and Sec | 4 | S sale" in rows[0]
    assert "1,434; 4,217 (2 lines)" in rows[0] and "2,682,009" in rows[0]
    assert "F tax withholding" in rows[1] and "| 12.5 |" in rows[1]
    assert "STEVENS MARK A | director | 4 | G gift | D | 500 |" in rows[2]
    assert "4/A (amended) | A award | A |" in rows[3]
    assert "NVIDIA CORP · CIK 0001045810 · 4 transactions from 2026-06-01 to 2026-11-19" in text
    assert "[Next page (older)](https://www.sec.gov/cgi-bin/own-disp?action=getissuer&" in text
    assert "&start=80)" in text
    assert "Prices are not part of this SEC report" in text


def test_insider_report_for_another_issuer_is_not_this_record() -> None:
    with pytest.raises(ValueError, match="incomplete"):
        own_markdown(own_page([], cik="0000320193"))


@pytest.mark.parametrize(
    ("label", "word"),
    [
        ("S-Sale", "S sale"),
        ("P-Purchase", "P purchase"),
        ("A-Award", "A award"),
        ("F-InKind", "F tax withholding"),
        ("G-Gift", "G gift"),
        ("M-Exempt", "M option exercise"),
        ("X-InTheMoney", "X option exercise"),
        ("C-Conversion", "C conversion"),
        ("D-Return", "D returned to issuer"),
        ("Q-Novel", "Q-Novel"),
    ],
)
def test_transaction_codes_carry_their_meaning(label: str, word: str) -> None:
    assert insiders.transaction(label) == word


def test_insider_report_by_ticker_resolves_one_sec_issuer() -> None:
    directory = {
        "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
        "1": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    }
    url = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=NVDA"
    record = target(url)
    assert record is not None
    resolved = insiders.resolve(record, json.dumps(directory).encode())
    assert resolved.endpoint == OWN and resolved.kind == "sec_insiders"
    text = official.parse(
        url,
        (raw(record.endpoint, directory), raw(OWN, own_page([], paged=False))),
        ScrapeOptions(),
    ).markdown
    assert "NVIDIA CORP · CIK 0001045810 · 0 transactions" in text and "start=80" not in text
