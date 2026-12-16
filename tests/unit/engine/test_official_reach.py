"""Different public addresses for one publisher record must retain identity and filters."""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import official, official_sec
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.adapters.official_urls import target
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_official_sources import no_browser

DATA = Path(__file__).parents[2] / "fixtures" / "official"
CASES = json.loads((DATA / "requests.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", [c for c in CASES if len(c["requests"]) == 1])
def test_native_address_has_the_same_record(case: dict[str, object]) -> None:
    urls = case["requests"]
    assert isinstance(urls, list)
    native, _ = urls[0]
    original = target(str(case["page"]))
    assert original is not None
    assert target(native) == original


def test_registry_public_search_translates_distinct_fields_and_preserves_results() -> None:
    url = "https://clinicaltrials.gov/search?cond=A%26B&intr=Example+Drug&term=adult"
    native = "https://clinicaltrials.gov/api/v2/studies?" + urlencode(
        {"query.cond": "A&B", "query.intr": "Example Drug", "query.term": "adult"}
    )
    record = target(url)
    assert record and record.endpoint == native and target(native) == record
    study = json.loads((DATA / "trial.json").read_text(encoding="utf-8"))
    body = json.dumps({"studies": [study], "nextPageToken": "abc"}).encode()
    raw = RawResource(native, native, 200, {}, body, datetime.now(UTC))
    doc = official.parse(url, (raw,), ScrapeOptions())
    assert "NCT07372144" in doc.markdown and "NOT_YET_RECRUITING" in doc.markdown
    assert "2026-01-28" in doc.markdown and "pageToken=abc" in doc.markdown


@pytest.mark.parametrize(
    "url",
    [
        "https://clinicaltrials.gov/search?cond=A&aggFilters=status:rec",
        "https://clinicaltrials.gov/api/v2/studies?query.cond=A&format=csv",
        "https://clinicaltrials.gov/api/v2/studies?query.cond=A&fields=Unknown",
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id=1,2",
        "https://www.sec.gov/edgar/browse/?CIK=AAA&owner=only",
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&company=Example&dateb=20240101",
        "https://api.bls.gov/publicAPI/v1/timeseries/data/ABC123?latest=true",
        "https://www.cpsc.gov/recall-products/car-seat?page=2",
    ],
)
def test_other_slices_keep_their_original_reading(url: str) -> None:
    assert target(url) is None


def raw(url: str, body: bytes) -> RawResource:
    return RawResource(url, url, 200, {}, body, datetime.now(UTC))


def test_archived_release_requires_its_original_dateline() -> None:
    url = "https://www.bls.gov/news.release/archives/cpi_10142026.htm"
    page = raw(
        url,
        b'<div id="bodytext"><pre>October 14, 2026 USDL-26-1234\n'
        b"CONSUMER PRICE INDEX - SEPTEMBER 2026\n\nA prior release.</pre></div>",
    )
    assert "October 14, 2026" in official.parse(url, (page,), ScrapeOptions()).markdown
    with pytest.raises(ValueError):
        official.parse(url.replace("10142026", "10152026"), (page,), ScrapeOptions())


def test_alert_event_maps_to_the_identical_native_filter() -> None:
    page = "https://www.weather.gov/wwamap/wwatxtget.php?cwa=usa&wwa=flood+warning"
    record = target(page)
    assert record and target(record.endpoint) == record


def test_campaign_number_limits_the_notice_to_matching_vehicles() -> None:
    url = "https://www.nhtsa.gov/recalls?nhtsaId=19V865000"
    record = target(url)
    assert record and target(record.endpoint) == record
    page = raw(record.endpoint, (DATA / "vehicle.json").read_bytes())
    doc = official.parse(url, (page,), ScrapeOptions())
    assert "2019 HONDA CR-V" in doc.markdown and "Remedy:" in doc.markdown
    with pytest.raises(ValueError):
        official.parse(url.replace("19V865000", "19V001000"), (page,), ScrapeOptions())


def _recall(number: int, park_outside: bool) -> dict[str, object]:
    sentence = "Dealers will replace the battery modules, free of charge. "
    return {
        "ModelYear": "2020",
        "Make": "EXAMPLE",
        "Model": "EV ONE",
        "NHTSACampaignNumber": f"2{number}V00{number}000",
        "parkIt": False,
        "parkOutSide": park_outside,
        "overTheAirUpdate": False,
        "ReportReceivedDate": f"0{number + 1}/01/202{number % 5}",
        "Component": "ELECTRICAL SYSTEM:PROPULSION SYSTEM:TRACTION BATTERY",
        "Summary": "Example Motors is recalling certain vehicles. " + sentence * 4,
        "Consequence": "A battery fire increases the risk of injury.",
        "Remedy": "Owners are advised to park outside after charging. " + sentence * 6,
    }


def test_vehicle_recalls_keep_every_campaign_and_its_flags() -> None:
    url = "https://api.nhtsa.gov/recalls/recallsByVehicle?make=example&model=ev+one&modelYear=2020"
    rows = [_recall(i, park_outside=i % 3 == 0) for i in range(9)]
    body = json.dumps({"Count": 9, "results": rows}).encode()
    md = official.parse(url, (raw(url, body),), ScrapeOptions()).markdown
    for row in rows:
        flags = f"Park it: no · Park outside: {'yes' if row['parkOutSide'] else 'no'}"
        assert f"## {row['NHTSACampaignNumber']} · ELECTRICAL" in md and flags in md
    assert md.count("Park outside: yes") == 3 and "Additional fields omitted" not in md
    remedies = [line for line in md.splitlines() if line.startswith("Remedy: ")]
    assert remedies and all(line.endswith("free of charge. […]") for line in remedies)
    note = next(line for line in md.splitlines() if "not shown for size" in line)
    listed = note.split(": ", 1)[1].split(". ", 1)[0].split(", ")
    assert len(listed) == 9 - len(remedies) and "campaignNumber=" + listed[0] in note
    single = "https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber=20V000000"
    body = json.dumps({"Count": 1, "results": rows[:1]}).encode()
    campaign = official.parse(single, (raw(single, body),), ScrapeOptions()).markdown
    assert "Park it: no · Park outside: yes · Over-the-air update: no" in campaign


def test_explicit_treasury_year_and_branded_page_aliases() -> None:
    url = (
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
        "TextView?type=daily_treasury_yield_curve&field_tdr_date_value=2026"
    )
    record = target(url)
    assert record and record == target(record.endpoint)
    assert target(url.partition("&")[0]) is None
    assert target("https://www.bls.gov/cpi/news.htm") == target(
        "https://www.bls.gov/news.release/cpi.nr0.htm"
    )
    label = "dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=11111111-1111-1111-1111-111111111111"
    assert target("https://www." + label) == target("https://" + label)


def test_release_uses_its_dateline_and_keeps_missing_observation_with_its_month() -> None:
    url = "https://www.bls.gov/news.release/cpi.nr0.htm"
    page = raw(
        url,
        b'<div id="bodytext"><pre>8:30 a.m. November 3, 2026 USDL-26-1001\n'
        b"CONSUMER PRICE INDEX - OCTOBER 2026\n\nThe headline rose slightly.</pre></div>",
    )
    table_url = "https://www.bls.gov/news.release/cpi.t05.htm"
    table = raw(
        table_url,
        b'<table id="cpipress5"><caption>Table 5. Test CPI</caption><thead><tr>'
        b'<th id="year">Unadjusted 12-month percent change</th><th id="chain">C-CPI-U</th>'
        b'<th id="index">CPI-U</th></tr></thead><tbody><tr><th id="old">September 2026</th>'
        b'<td headers="old year chain">3.6</td><td headers="old year index">3.7</td></tr>'
        b'<tr><th id="new">October 2026</th><td headers="new year chain">-</td>'
        b'<td headers="new year index">-</td></tr></tbody></table>',
    )
    md = official.parse(url, (page, table), ScrapeOptions()).markdown
    for text in (
        "November 3, 2026",
        "October 2026 12-month change unavailable",
        "September 2026 12-month change: 3.7%",
        "headline rose slightly",
    ):
        assert text in md
    assert (
        "September 2026 12-month change: 3.7%"
        in official.parse(table_url, (table,), ScrapeOptions()).markdown
    )
    assert "C-CPI-U" in official.parse(table_url, (table,), ScrapeOptions()).markdown
    assert "headline rose slightly" in official.parse(url, (page,), ScrapeOptions()).markdown


def test_zone_forecast_preserves_zone_without_a_point_temperature() -> None:
    url = "https://forecast.weather.gov/MapClick.php?zoneid=CAZ072"
    native = "https://api.weather.gov/zones/forecast/CAZ072/forecast"
    record = target(url)
    assert record and record == target(native)
    data = {
        "zone": native.removesuffix("/forecast"),
        "updated": "2026-06-21T10:00:00Z",
        "periods": [{"name": "Tonight", "detailedForecast": "Lows from 35 to 40."}],
    }
    page = raw(native, json.dumps({"properties": data}).encode())
    md = official.parse(url, (page,), ScrapeOptions()).markdown
    assert "CAZ072" in md and "Lows from 35 to 40." in md


def test_table_missing_value_keeps_both_levels_of_its_heading() -> None:
    url = "https://www.bls.gov/news.release/cpi.t01.htm"
    page = raw(
        url,
        b'<table id="cpipress1"><caption>June indexes</caption><thead><tr>'
        b'<th id="type">Unadjusted change</th><th id="period">Year over year</th>'
        b'</tr></thead><tbody><tr><th id="row">All items</th>'
        b'<td headers="row type period">-</td></tr></tbody></table>',
    )
    assert (
        "Unadjusted change · Year over year: -"
        in official.parse(url, (page,), ScrapeOptions()).markdown
    )


def test_filing_index_cannot_substitute_another_years_filing() -> None:
    path = "https://www.sec.gov/Archives/edgar/data/1559720/"
    acc = "0001559720-26-000004"
    url = f"{path}{acc.replace('-', '')}/{acc}-index.htm"
    data = json.loads((DATA / "facts.json").read_bytes())
    rows = data["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
    rows.append(
        dict(rows[-1], start="2026-01-01", end="2026-12-31", accn="0001559720-27-000001", val=999)
    )
    rec = target(url)
    assert rec
    page = raw(rec.endpoint, json.dumps(data).encode())
    text = official.parse(url, (page,), ScrapeOptions()).markdown
    assert "2,511,000,000" in text and "999 USD" not in text and acc in text
    flat_index = f"{path}{acc}-index.html"
    assert official.parse(flat_index, (page,), ScrapeOptions()).markdown == text
    assert target(url.replace("26-000004-index", "26-000005-index")) is None


def test_pinned_label_must_agree_with_spl_version() -> None:
    setid = "11111111-1111-1111-1111-111111111111"
    url = f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={setid}&version=2"
    body = (
        f'<document><setId root="{setid}"/><title>Example</title><effectiveTime value="20250201"/>'
        '<versionNumber value="2"/><section><title>Use</title><text>Example instructions</text>'
        "</section></document>"
    ).encode()
    assert "version 2" in official.parse(url, (raw(url, body),), ScrapeOptions()).markdown
    with pytest.raises(ValueError):
        official.parse(url.replace("version=2", "version=1"), (raw(url, body),), ScrapeOptions())


def test_exact_issuer_resolution_refuses_ambiguous_names() -> None:
    url = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&company=Acme&type=10-K"
    rec = target(url)
    assert rec
    first = {"ticker": "ACME", "title": "Acme Inc.", "cik_str": 17}
    second = {"ticker": "ACM", "title": "Acme Corp.", "cik_str": 18}
    assert official_sec.issuer(rec, json.dumps({"0": first}).encode()).key == "0000000017"
    with pytest.raises(ValueError):
        official_sec.issuer(rec, json.dumps({"0": first, "1": second}).encode())
    filing = json.loads((DATA / "sec.json").read_bytes())
    filing["cik"] = 17
    md = official.parse(
        url,
        (raw(url, json.dumps({"0": first}).encode()), raw(url, json.dumps(filing).encode())),
        ScrapeOptions(),
    ).markdown
    assert "Form 10-K" in md and "Form 10-Q" not in md


def test_cpsc_category_follows_only_a_single_recall_and_keeps_product_scope() -> None:
    url = "https://www.cpsc.gov/recall-products/widgets"
    path = "/Recalls/2026/Acme-Widgets"
    article = f'<article id="recall-product-node"><h2><a href="{path}">Widgets</a></h2></article>'
    row = json.loads((DATA / "product.json").read_bytes())[0]
    row.update(
        URL="https://www.cpsc.gov" + path,
        Description="Only the bracket is recalled.",
        RemedyOptions=[{"Option": "Refund"}],
    )
    api = raw("https://www.saferproducts.gov/RestWebServices/Recall", json.dumps([row]).encode())
    md = official.parse(url, (raw(url, article.encode()), api), ScrapeOptions()).markdown
    assert "Only the bracket" in md and " · Remedy: Refund" in md
    with pytest.raises(ValueError):
        official.parse(url, (raw(url, (article + article).encode()), api), ScrapeOptions())


def test_grid_and_state_read_native_forecast_and_alert_dates() -> None:
    grid = "https://api.weather.gov/gridpoints/REV/34,81/forecast"
    state = "https://beta.weather.gov/forecast/state/CA/alerts/"
    assert (
        "grid REV/34,81"
        in official.parse(
            grid, (raw(grid, (DATA / "forecast.json").read_bytes()),), ScrapeOptions()
        ).markdown
    )
    rec = target(state)
    assert rec and rec.endpoint == "https://api.weather.gov/alerts/active?area=CA"
    assert (
        "feed updated"
        in official.parse(
            state, (raw(rec.endpoint, (DATA / "alerts.json").read_bytes()),), ScrapeOptions()
        ).markdown
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nhtsa.gov/recalls?vymm=2020+ALPHA+MOTORS+EX+PLUS",
        "https://www.nhtsa.gov/recalls?vymm=2020%20alpha%20motors%20ex%20plus",
    ],
)
async def test_vehicle_lookup_resolves_published_make_before_requesting_campaigns(url: str) -> None:
    make_list = "https://api.nhtsa.gov/products/vehicle/makes?modelYear=2020&issueType=r"
    recalls = "https://api.nhtsa.gov/recalls/recallsByVehicle?" + urlencode(
        {"make": "ALPHA MOTORS", "model": "EX PLUS", "modelYear": "2020"}
    )
    vehicle = json.loads((DATA / "vehicle.json").read_bytes())
    for row in vehicle["results"]:
        row.update(Make="ALPHA MOTORS", Model="EX PLUS", ModelYear="2020")
    expected = iter(
        [
            (make_list, {"results": [{"modelYear": "2020", "make": "ALPHA MOTORS"}]}),
            (recalls, vehicle),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        endpoint, contents = next(expected)
        assert str(request.url) == endpoint
        return httpx.Response(200, json=contents)

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(handler)) as direct:
        ctx = FetchContext(url, direct, gate, no_browser, Settings(), time.monotonic() + 5)
        capture = await fetch(ctx, ScrapeOptions())
    assert capture and next(expected, None) is None
    assert "2020 ALPHA MOTORS EX PLUS" in capture.parse(ScrapeOptions()).markdown


async def test_exhausted_native_bls_budget_stops_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(official, "_bls_request", lambda _: False)
    url = "https://api.bls.gov/publicAPI/v1/timeseries/data/ABCD"

    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail(str(request.url))

    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(unexpected)) as direct:
        ctx = FetchContext(url, direct, gate, no_browser, Settings(), time.monotonic() + 5)
        capture = await fetch(ctx, ScrapeOptions())
    assert capture
    capture.save(tmp_path)
    doc = AdapterCapture.load(tmp_path).parse(ScrapeOptions())
    assert doc.status == "error" and doc.error and "daily" in doc.error and doc.http_status is None


def test_cpsc_query_can_return_accessories_with_their_actual_product_name() -> None:
    url = (
        "https://www.saferproducts.gov/RestWebServices/Recall?"
        "format=json&ProductName=widget&RecallDateStart=2024-01-01"
    )
    body = json.dumps(
        [
            {
                "URL": "https://www.cpsc.gov/Recalls/2025/Example-Widget",
                "Title": "Example widget bracket",
                "RecallNumber": "25001",
                "RecallDate": "2025-02-01",
                "Hazards": [{"Name": "Detachment"}],
                "RemedyOptions": [{"Option": "Refund"}],
            }
        ]
    ).encode()
    doc = official.parse(url, (raw(url, body),), ScrapeOptions())
    assert (
        "2025-02-01 · Example widget bracket" in doc.markdown and "Remedy: Refund" in doc.markdown
    )


def test_projection_without_update_date_and_empty_search_are_valid() -> None:
    url = (
        "https://clinicaltrials.gov/api/v2/studies?query.intr=Example"
        "&fields=NCTId,BriefTitle,OverallStatus"
    )
    study = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT00000001", "briefTitle": "Example study"},
            "statusModule": {"overallStatus": "COMPLETED"},
        }
    }
    doc = official.parse(
        url, (raw(url, json.dumps({"studies": [study]}).encode()),), ScrapeOptions()
    )
    assert "COMPLETED" in doc.markdown and "last update posted" not in doc.markdown
    assert (
        "0 studies on this page"
        in official.parse(url, (raw(url, b'{"studies":[]}'),), ScrapeOptions()).markdown
    )
