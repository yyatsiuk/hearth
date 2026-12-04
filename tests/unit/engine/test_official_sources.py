"""Exercise public page routing, request identity, no-match fallback and replay."""

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth import __version__
from hearth.config import Settings, hearth_home
from hearth.engine import Engine
from hearth.engine.adapters import official
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.adapters.official_data import bls
from hearth.engine.adapters.official_text import label, pubmed
from hearth.engine.adapters.official_urls import Record, target
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.request_context import original_public
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate

PAGE = "https://clinicaltrials.gov/study/NCT07372144"
API = "https://clinicaltrials.gov/api/v2/studies/NCT07372144"
DATA = Path(__file__).parents[2] / "fixtures" / "official"


async def no_browser(url: str) -> RawResource:
    raise AssertionError(url)


async def test_record_and_capture(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and str(request.url) == API
        assert request.headers["User-Agent"].startswith("hearth/")
        return httpx.Response(200, content=(DATA / "trial.json").read_bytes())

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(handler)) as direct:
        ctx = FetchContext(PAGE, direct, gate, no_browser, Settings(), time.monotonic() + 10)
        capture = await fetch(ctx, ScrapeOptions())
    assert capture
    capture.save(tmp_path)
    doc = AdapterCapture.load(tmp_path).parse(ScrapeOptions())
    assert doc.url == PAGE and doc.tier == "adapter"
    for fact in ("NCT07372144", "2026-01-28", "2028-06-01", "NOT_YET_RECRUITING"):
        assert fact in doc.markdown
    assert len(doc.markdown) < 6000


async def test_repeated_alert_polls_wait_for_the_publisher_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    cooldown = EndpointCooldown(clock=lambda: now)
    waited = []

    async def advance(seconds: float) -> None:
        nonlocal now
        waited.append(seconds)
        now += seconds

    monkeypatch.setattr(asyncio, "sleep", advance)
    async with cooldown.nws_alert_poll(100) as ready:
        assert ready
        now = 2
    now = 7
    async with cooldown.nws_alert_poll(12) as ready:
        assert not ready
    async with cooldown.nws_alert_poll(100):
        assert now == 32
    assert waited == [25]


async def test_native_alert_feed_reports_actual_zero_and_defers_a_second_request(
    tmp_path: Path,
) -> None:
    url = "https://api.weather.gov/alerts/active?area=CA"
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == url
        calls.append(str(request.url))
        return httpx.Response(200, json={"updated": "2026-11-23T00:00:00Z", "features": []})

    gate, cooldown = SchemeGate(), EndpointCooldown()
    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as direct:
        for index in range(2):
            ctx = FetchContext(
                url, direct, gate, no_browser, Settings(), time.monotonic() + 2, cooldown
            )
            capture = await fetch(ctx, ScrapeOptions())
            assert capture
            if index == 0:
                assert "0 alerts" in capture.parse(ScrapeOptions()).markdown
            else:
                capture.save(tmp_path)
                doc = AdapterCapture.load(tmp_path).parse(ScrapeOptions())
                assert doc.error and "30 seconds" in doc.error and doc.http_status is None
    assert calls == [url]


@pytest.mark.parametrize("status", [404, 410, 429])
async def test_missing_record_or_quota(status: int) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == API
        calls.append(request.url)
        return httpx.Response(status)

    gate, cooldown = SchemeGate(), EndpointCooldown()
    async with DirectClient(gate, transport=httpx.MockTransport(handler)) as direct:
        ctx = FetchContext(
            PAGE, direct, gate, no_browser, Settings(), time.monotonic() + 10, cooldown
        )
        if status == 429:
            for _ in range(2):
                result = await fetch(ctx, ScrapeOptions())
                assert result and result.parse(ScrapeOptions()).http_status == 429
        else:
            assert await fetch(ctx, ScrapeOptions()) is None
    assert len(calls) == 1


@pytest.mark.parametrize("case", json.loads((DATA / "requests.json").read_text()))
async def test_publisher_requests_and_results(case: dict[str, Any]) -> None:
    expected = iter(case["requests"])

    def respond(request: httpx.Request) -> httpx.Response:
        url, fixture = next(expected)
        assert request.method == "GET" and str(request.url) == url
        assert request.headers["user-agent"].startswith("hearth/")
        return httpx.Response(200, content=(DATA / fixture).read_bytes())

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as direct:
        ctx = FetchContext(
            case["page"], direct, gate, no_browser, Settings(), time.monotonic() + 10
        )
        capture = await fetch(ctx, ScrapeOptions())
    assert capture and next(expected, None) is None
    doc = capture.parse(ScrapeOptions())
    assert case["fact"] in doc.markdown and len(doc.markdown) <= 6000
    assert "Record outline" in doc.markdown and doc.url == case["page"]


@pytest.mark.parametrize(
    "url",
    [
        PAGE + "?tab=results",
        PAGE + "/history",
        PAGE + "#eligibility",
        "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=x&version=2",
        "https://forecast.weather.gov/MapClick.php?lat=30&lat=40&lon=-77",
        "https://forecast.weather.gov/MapClick.php?lat=40&lon=-77&FcstType=digital",
        "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V/SUV/AWD#complaints",
        "https://www.nhtsa.gov/recalls?vin=example",
        "https://www.sec.gov/Archives/edgar/data/1/full.htm",
        "https://www.bls.gov/news.release/cpi.t02.htm",
    ],
)
def test_unrepresented_views_stay_pages(url: str) -> None:
    assert target(url) is None


async def test_contact_from_file_only_and_no_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_OFFICIAL_SOURCES__CONTACT", "ambient@example.org")
    assert official._contact() is None
    p = hearth_home() / "config.toml"
    fingerprint = Settings().policy_hash
    p.write_text('[official_sources]\ncontact = "operator@example.org"\n')
    assert Settings().policy_hash == fingerprint

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "data.sec.gov"
        assert request.headers["user-agent"].endswith(" (operator@example.org)")
        return httpx.Response(302, headers={"location": "https://example.org/"})

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as direct:
        ctx = FetchContext(
            "https://www.sec.gov/edgar/browse/?CIK=1",
            direct,
            gate,
            no_browser,
            Settings(),
            time.monotonic() + 5,
        )
        with pytest.raises(AdapterEndpointError):
            await fetch(ctx, ScrapeOptions())


def test_bls_daily_quota_survives_new_connections() -> None:
    assert all(official._bls_request(1) for _ in range(25))
    assert not official._bls_request(86400)
    assert official._bls_request(86401)


def test_missing_year_ago_index_keeps_change_with_its_own_month() -> None:
    summary = bls(Record("bls", "CUUR0000SA0", ""), (DATA / "cpi.json").read_bytes())
    assert any("October 2026 12-month change unavailable" in field for field in summary.fields)
    assert any("September 2026 12-month change: 3.7%" in field for field in summary.fields)


def test_pubmed_prioritizes_results_with_unassigned_nlm_category() -> None:
    summary = pubmed(Record("pubmed", "39070254", ""), (DATA / "pubmed.xml").read_bytes())
    sections = [field.splitlines()[0] for field in summary.fields if field.startswith("## ")]
    assert sections == ["## RESULTS", "## METHODS"]


async def test_official_refusal_names_setting_without_an_invented_contact() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == f"hearth/{__version__}"
        return httpx.Response(403, text="server error page")

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(refuse)) as direct:
        ctx = FetchContext(
            "https://www.sec.gov/edgar/browse/?CIK=1",
            direct,
            gate,
            no_browser,
            Settings(),
            time.monotonic() + 5,
        )
        capture = await fetch(ctx, ScrapeOptions())
    assert capture
    doc = capture.parse(ScrapeOptions())
    assert doc.block and "[official_sources] contact" in doc.block.suggestion
    assert doc.status == "blocked" and not doc.markdown and not capture.resources[-1].body


def test_mixed_label_text_keeps_dose_and_population_in_one_row() -> None:
    xml = b"""<document><setId root="s"/><title>Label</title><effectiveTime value="20250101"/>
    <section><title>Directions</title><text><paragraph>Use the supplied measure.</paragraph>
    <table><tr><td>Population A</td><td>One unit</td></tr>
    <tr><td>Population B</td><td>Ask a clinician</td></tr></table></text></section></document>"""
    fields = label(Record("label", "s", ""), xml).fields
    assert (
        "Use the supplied measure.\nPopulation A | One unit\nPopulation B | Ask a clinician"
        in fields[1]
    )


async def test_empty_api_answer_continues_to_the_original_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V#recalls"

    def missing(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.nhtsa.gov"
        return httpx.Response(200, json={"Count": 0, "results": []})

    gate = SchemeGate()

    async def page(
        original: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        assert original == url
        return ScrapeResult(
            Document(
                url=url,
                final_url=url,
                status="ok",
                markdown="Ordinary vehicle page",
                fetched_at=datetime.now(UTC),
            )
        )

    async with Engine(cache=NullCache(), gate=gate) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=httpx.MockTransport(missing))
        install_browser_read(monkeypatch, engine, page)
        result = await engine.scrape(url)
    assert result.ok and result.markdown == "Ordinary vehicle page"


@pytest.mark.parametrize(
    ("body", "valid"),
    [
        ({"Count": 0, "results": []}, True),
        ({"Count": 1, "results": []}, False),
        ({"Count": False, "results": []}, False),
        ({"Count": 0, "results": {}}, False),
    ],
)
async def test_original_public_recalls_accepts_a_valid_empty_answer(
    body: dict[str, object], valid: bool
) -> None:
    url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V#recalls"
    endpoint = "https://api.nhtsa.gov/recalls/recallsByVehicle?make=HONDA&model=CR-V&modelYear=2019"
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and str(request.url) == endpoint
        calls.append(str(request.url))
        return httpx.Response(200, json=body)

    gate = SchemeGate()
    async with Engine(cache=NullCache(), gate=gate) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=httpx.MockTransport(respond))
        with original_public(lambda _: False):
            doc = await engine.scrape(url)
    assert calls == [endpoint]
    assert doc.ok is valid
    if valid:
        assert "0 model-year campaigns" in doc.markdown
