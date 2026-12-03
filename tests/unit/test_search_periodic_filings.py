"""Selection of a periodic filing through search's identified SEC requests."""

from datetime import date, timedelta

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon.search_sources import SearchSources
from hearth.engine.adapters.official_sec_query import filing_query
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.search_output import _listing
from hearth.temporal import requested_period
from tests.unit.engine.test_pr_direct_security import Peer

_CIK = "0000000042"
_DIRECTORY = "https://www.sec.gov/files/company_tickers.json"
_SUBMISSIONS = f"https://data.sec.gov/submissions/CIK{_CIK}.json"
_ASSETS = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{_CIK}/us-gaap/Assets.json"
_NAME = "Fixture Issuer"
_WEB = SearchResult(url="https://example.org/results", title="Web listing")

type Row = tuple[str, str]


async def _first(
    wording: str,
    rows: list[Row],
    *,
    close: str = "1231",
    labels: dict[int, tuple[int, str]] | None = None,
    repeat: bool = False,
) -> SearchResult:
    """Use the row's index in its URL so two filings for the same date stay distinct."""
    recent: dict[str, list[str]] = {
        key: []
        for key in ("form", "reportDate", "filingDate", "accessionNumber", "primaryDocument")
    }
    assets = []
    for index, (form, end) in enumerate(rows):
        acc = f"0000000042-26-{index:06d}"
        filed = (date.fromisoformat(end) + timedelta(days=35)).isoformat()
        for key, value in zip(recent, (form, end, filed, acc, f"doc-{index}.htm"), strict=True):
            recent[key].append(value)
        if labels and index in labels:
            fy, fp = labels[index]
            assets.append(
                {"end": end, "accn": acc, "form": form, "filed": filed, "fy": fy, "fp": fp}
            )

    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append((request.method, url))
        if url == _DIRECTORY:
            payload = {
                "0": {"title": _NAME, "cik_str": 42, "ticker": "TSTX"},
                "1": {"title": "Other Issuer", "cik_str": 99, "ticker": "TSTY"},
            }
        elif url == _SUBMISSIONS:
            payload = {
                "cik": _CIK,
                "name": _NAME,
                "fiscalYearEnd": close,
                "filings": {"recent": recent},
            }
        elif url == _ASSETS and labels is not None:
            payload = {"cik": 42, "taxonomy": "us-gaap", "tag": "Assets", "units": {"USD": assets}}
        else:
            raise AssertionError(f"Unexpected request: {url}")
        return httpx.Response(
            200, json=payload, extensions={"network_stream": Peer("93.184.216.34")}
        )

    async def dns(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    query = f"{_NAME} {wording}"
    original = SearchResponse(query=query, results=(_WEB,), cached=True)

    async def engines() -> SearchResponse:
        return original

    # The public reader's service floor still applies to both mock data-host requests.
    settings = Settings(
        policy_defaults=PolicySettings(default_min_interval_s=0, default_jitter_s=0)
    )
    sources = SearchSources(
        PolicyGate(settings, resolver=dns), transport=httpx.MockTransport(respond)
    )
    try:
        result = await sources(query, SearchOptions(), engines())
        if repeat:
            again = await sources(query + " net income", SearchOptions(), engines())
            assert again.results[0] == result.results[0]
            assert calls.count(("GET", _ASSETS)) == 1
            # A new accession for the same period has to prove its own FY.
            recent["accessionNumber"][0] = "0000000042-26-999999"
            assert await sources(query, SearchOptions(), engines()) is original
    finally:
        await sources.close()
    allowed = [("GET", _DIRECTORY), ("GET", _SUBMISSIONS)]
    if labels is not None:
        allowed.append(("GET", _ASSETS))
    # Errors in an optional lookup are values, so check the actual requests outside the fake.
    if repeat:
        assert calls == [*allowed, *allowed[:2], *allowed]
    else:
        assert calls == allowed[: len(calls)]
    if result.results[0] == _WEB:
        assert result is original
    return result.results[0]


@pytest.mark.parametrize(
    "wording",
    [
        '10-K 2025 "Revenue" "$12,2" million year ended December 31, 2025 '
        "compared to $11,102 million",
        "fiscal 2025 10-K net income full year ended December 2025",
        "fourth quarter and full year 2025 financial results revenue full year",
    ],
)
async def test_repeated_year_or_combined_results_select_the_annual_document(wording: str) -> None:
    result = await _first(
        wording, [("8-K", "2026-02-05"), ("10-K", "2025-12-31"), ("10-Q", "2025-09-30")]
    )
    assert result.title == f"[Primary source] {_NAME} · Form 10-K"
    assert result.url.endswith("/doc-1.htm") and result.published == "2026-02-04"


@pytest.mark.parametrize(
    ("wording", "form"),
    [
        ("full year 2025 financial results", "20-F"),
        ("reports financial results for the full year 2025", "40-F"),
        ("Form 20-F fiscal 2025", "20-F"),
        ("Form 40-F risk factors fiscal 2025", "40-F"),
        ("fiscal year 2025 financial results", "20-F"),
        ("2025 Form 20-F filing", "20-F"),
        ("20-F 2025 Item 1A risk factors", "20-F"),
    ],
)
async def test_foreign_annual_results_keep_the_actual_form(wording: str, form: str) -> None:
    result = await _first(wording, [("6-K", "2025-12-31"), (form, "2025-12-31")])
    assert result.title == f"[Primary source] {_NAME} · Form {form}"


@pytest.mark.parametrize(
    ("wording", "close", "end"),
    [
        ("10-Q Q3 2026 net income", "1231", "2026-09-30"),
        ("third quarter fiscal 2026 revenue", "0925", "2026-06-27"),
        ("quarter ended June 27, 2026 net sales", "0925", "2026-06-27"),
        ("Form 10-Q for the quarter ended June 27, 2026", "0925", "2026-06-27"),
        ("Q1 2026 10-Q", "0925", "2025-12-27"),
    ],
)
async def test_quarter_uses_report_period_not_filing_date(
    wording: str, close: str, end: str
) -> None:
    result = await _first(
        wording,
        [("8-K", end), ("10-Q", end), ("10-Q/A", end)],
        close=close,
        labels={1: (2026, "Q1" if end == "2025-12-27" else "Q3")},
    )
    assert result.title == f"[Primary source] {_NAME} · Form 10-Q"
    assert result.url.endswith("/doc-1.htm") and end in result.snippet


@pytest.mark.parametrize(("fy", "selected"), [(2027, 0), (2026, 1)])
async def test_one_january_calendar_two_conventions_for_naming_the_year(
    fy: int, selected: int
) -> None:
    rows = [("10-Q", "2026-11-01"), ("10-Q", "2027-10-31")]
    result = await _first(
        "announces financial results third quarter fiscal 2027 segment revenue",
        rows,
        close="0131",
        labels={0: (fy, "Q3"), 1: (fy + 1, "Q3")},
    )
    assert result.title == f"[Primary source] {_NAME} · Form 10-Q"
    assert result.url.endswith(f"/doc-{selected}.htm")
    # The quarter closed in the calendar year before the one the fiscal year is named for.
    # The listing must carry the matched label, not a warning that it is the wrong year.
    assert result.snippet.startswith("Fiscal year 2027, third quarter. Quarter ended ")
    listed = _listing(1, result, requested_period("third quarter fiscal 2027 segment revenue"))
    assert "Period: 2027" in listed and "before 2027" not in listed


@pytest.mark.parametrize(
    "wording",
    [
        "10-K 2025 versus 2024 revenue",
        "10-K revenue target for 2025",
        "10-K revenue of $2025 million",
        "10-K revenue 2025 million",
        "10-K 2025 revenue full year ended September 2025",
        "10-K 2025 8-K net income",
        "10-K/A 2025 financial results",
        "10-Q 2025 revenue",
        "10-Q Q2 and Q3 2025",
        "Q3 2025 and annual results",
        "full year 2025 results quarter ended September 30, 2025",
        "10-K fiscal 2025-26",
        "full year 2025 financial results -10-K",
        'full year 2025 financial results -"10-K"',
        "10-Q Q3 2025 -profit",
        "10-K/A net income for fiscal 2025",
        "revenue target 2025 10-K",
        "10-K 2025 quarterly results",
        "Q3 2025 fourth quarter 2025",
        "10-K 2025 Form 4",
        "10-KT 2025 revenue",
        "10-Q Q4 2025 revenue",
        "10-K Q3 2025",
        "third quarter and full year 2025 financial results",
        "announces financial results for its customer Other Issuer third quarter fiscal 2025",
        "financial results third quarter fiscal 2025 revenue forecast",
        "quarter ended September 31, 2025",
        "quarter ended August 30, 2025",
        "announces 2025 financial results",
    ],
)
async def test_ambiguous_or_unsupported_request_keeps_the_web_listing(wording: str) -> None:
    assert await _first(wording, [("10-K", "2025-12-31"), ("10-Q", "2025-09-30")]) == _WEB


@pytest.mark.parametrize(
    ("wording", "rows", "close"),
    [
        (
            "full year 2025 financial results",
            [("20-F", "2025-12-31"), ("40-F", "2025-12-31")],
            "1231",
        ),
        ("10-Q Q3 2025", [("10-Q", "2025-09-30"), ("10-Q", "2025-09-29")], "1231"),
        (
            "third quarter fiscal 2025 revenue",
            [("6-K", "2025-09-30"), ("8-K", "2025-09-30")],
            "1231",
        ),
        ("10-Q Q3 2025", [("10-Q", "2025-09-30")], ""),
        ("10-Q Q3 2025", [("10-Q", "2025-08-01")], "1231"),
        ("10-Q Q3 2025", [("10-Q", "2025-10-30")], "0131"),
        ("10-Q Q3 2025", [("10-K", "2025-03-31"), ("10-Q", "2025-09-30")], "1231"),
    ],
)
async def test_unsupported_calendar_or_no_unique_original_form_keeps_web(
    wording: str, rows: list[Row], close: str
) -> None:
    assert await _first(wording, rows, close=close, labels={}) == _WEB


async def test_an_explicit_year_label_and_an_early_close_both_need_to_agree() -> None:
    wording = "FY2025 10-K fiscal year ended January 31, 2025"
    assert (
        await _first(wording, [("10-K", "2025-01-31")], close="0131", labels={0: (2024, "FY")})
        == _WEB
    )


async def test_conflicting_point_in_time_filing_dates_do_not_establish_a_quarter() -> None:
    rows = [("10-Q", "2026-10-31"), ("10-Q", "2027-10-31")]
    assert (
        await _first("Q3 fiscal 2027 revenue", rows, close="0131", labels={0: (2027, "Q2")}) == _WEB
    )


async def test_midyear_close_can_also_use_the_start_year_label() -> None:
    rows = [("10-Q", "2026-03-31"), ("10-Q", "2027-03-31")]
    result = await _first(
        "Q3 FY2026 revenue", rows, close="0630", labels={0: (2025, "Q3"), 1: (2026, "Q3")}
    )
    assert result.url.endswith("/doc-1.htm")


@pytest.mark.parametrize(
    "wording",
    [
        "full year 2025 financial results",
        "10-K FY2025",
        "10-K 2025",
        "full year 2025 financial results 10-K",
    ],
)
async def test_annual_report_uses_the_issuers_label_for_a_midyear_close(wording: str) -> None:
    rows = [("10-K", "2025-06-30"), ("10-K", "2026-06-30")]
    result = await _first(
        wording,
        rows,
        close="0630",
        labels={0: (2024, "FY"), 1: (2025, "FY")},
    )
    assert result.url.endswith("/doc-1.htm")


async def test_calendar_year_history_establishes_quarter_without_an_extra_request() -> None:
    rows = [("10-K", "2025-12-31"), ("10-Q", "2026-09-30")]
    assert (await _first("Q3 2026 10-Q", rows)).url.endswith("/doc-1.htm")


async def test_a_lone_historical_quarter_cannot_establish_the_old_calendar() -> None:
    assert await _first("Q3 2025 revenue", [("10-Q", "2025-09-30")], labels={}) == _WEB


async def test_exact_quarter_end_does_not_prove_an_additional_fiscal_year_label() -> None:
    rows = [("10-Q", "2026-07-26")]
    result = await _first(
        "FY2026 10-Q quarter ended July 26, 2026", rows, close="0131", labels={0: (2027, "Q2")}
    )
    assert result == _WEB


async def test_related_searches_reuse_confirmation_only_for_the_same_filings() -> None:
    result = await _first(
        "10-K fiscal 2026",
        [("10-K", "2026-09-28")],
        close="0930",
        labels={0: (2026, "FY")},
        repeat=True,
    )
    assert result.title == f"[Primary source] {_NAME} · Form 10-K"


@pytest.mark.parametrize(
    ("wording", "form", "year"),
    [
        ("10-K fiscal 2026 IrisPhone net sales Greater China", "10-K", 2026),
        ("10-K fiscal 2026 research and development expense", "10-K", 2026),
        ("10-K 2026 risk factors supply chain concentration", "10-K", 2026),
        ("10-K fiscal 2026 Intelligent Cloud segment revenue", "10-K", 2026),
        ("10-K 2025 automotive regulatory credits revenue", "10-K", 2025),
        ("10-K fiscal 2026 membership fee revenue", "10-K", 2026),
        ("10-K 2025 Cirrus Cloud operating income", "10-K", 2025),
        ("20-F fiscal 2026 vehicle unit sales", "20-F", 2026),
        ("40-F fiscal 2026 ore reserves & recovery assumptions", "40-F", 2026),
        ("10-Q Q3 2026 specialized coatings backlog", "10-Q", 2026),
        ("10-K 2025 compared to Other Issuer revenue", "10-K", 2025),
        ("FY2026 net sales 10-K", "10-K", 2026),
        ("FY2026 mine closure obligations 10-K", "10-K", 2026),
        ("fiscal 2026 net income Form 10-K", "10-K", 2026),
        ("FY2026 ore reserves in its 40-F", "40-F", 2026),
        ("10-K fiscal 2025 annual revenue compared to the customer", "10-K", 2025),
    ],
)
async def test_explicit_report_accepts_free_text(wording: str, form: str, year: int) -> None:
    rows = [
        ("10-K", f"{year - 1}-12-31"),
        (form, f"{year}-09-30" if form == "10-Q" else f"{year}-12-31"),
    ]
    result = await _first(wording, rows)
    assert result.title == f"[Primary source] {_NAME} · Form {form}"
    assert result.url.endswith("/doc-1.htm")


@pytest.mark.parametrize(
    ("wording", "form"),
    [
        ("annual report 2026 net sales", "10-K"),
        ("annual report 2026", "20-F"),
        ("fiscal 2026 full year results net income", "40-F"),
        ("Q3 2026 coatings segment revenue in northern markets", "10-Q"),
        ("financial results for the third quarter fiscal 2026 regional breakdown", "10-Q"),
        ("results for Q3 2026 regional breakdown", "10-Q"),
        ("Q3 2026 operating cash flow for the distribution division", "10-Q"),
        ("annual report regional distribution results fiscal 2026", "10-K"),
        ("Q3 2026 experimental division operating results", "10-Q"),
    ],
)
async def test_inferred_report_accepts_a_financial_subject(wording: str, form: str) -> None:
    end = "2026-09-30" if form == "10-Q" else "2026-12-31"
    result = await _first(wording, [("10-K", "2025-12-31"), (form, end)])
    assert result.title == f"[Primary source] {_NAME} · Form {form}"


@pytest.mark.parametrize(
    "wording",
    [
        "Q3 2026",
        "Q3 2026 product launch date",
        "Q3 2026 clinical trial results",
        "Q3 2026 earnings call date",
        "Q3 2026 revenue forecast",
        "Q3 2026 expected revenue",
        "Q3 2026 analyst consensus EPS prediction",
        "Q3 2026 earnings announcement date",
        "Q3 2026 sales manager job openings",
        "Q3 2026 revenue compared to Other Issuer",
        "Q3 2026 Other Issuer's earnings",
        "annual report for Other Issuer fiscal 2026 net sales",
        "annual report 2026 versus Other Issuer annual report",
        "fiscal 2026 Other Issuer's 10-K net sales",
        "10-K fiscal 2026 versus Other Issuer S-1",
        "10-K fiscal 2026 versus Other Issuer DEF 14A",
        "10-K fiscal 2026 vs Other Issuer Schedule 13G",
        "10-K accounting policy change effective January 1, 2026",
        "10-K 2026 quarter ended March 31, 2026",
        "10-Q Q3 2026 quarter ended September 30, 2026 quarter ended June 30, 2026",
        "10-K/A 2026 accounting policies",
    ],
)
def test_conflicting_filing_or_no_reported_results_skips_lookup(wording: str) -> None:
    assert filing_query(f"{_NAME} {wording}") is None


async def test_annual_report_requires_one_original_annual_form() -> None:
    rows = [("20-F", "2026-12-31"), ("40-F", "2026-12-31"), ("8-K", "2026-12-31")]
    assert await _first("annual report 2026 net sales", rows) == _WEB


@pytest.mark.parametrize("owner", ["Other Issuer", "TSTY"])
async def test_another_filer_directly_before_the_form_keeps_web(owner: str) -> None:
    assert await _first(f"FY2026 {owner} 10-K", [("10-K", "2026-12-31")]) == _WEB


@pytest.mark.parametrize("metric", ["Other Issuer revenue", "income for Other Issuer"])
async def test_inferred_figure_names_another_filer(metric: str) -> None:
    rows = [("10-K", "2025-12-31"), ("10-Q", "2026-09-30")]
    assert await _first(f"Q3 2026 {metric}", rows) == _WEB
