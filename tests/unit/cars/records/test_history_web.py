"""Synthetic replays for the public VIN workflow."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.engine.ladder.signed_in import SignedIn
from hearth.models import Document, SearchResponse, SearchResult
from hearth.offers.cars.contracts import CarQuery, Ref
from hearth.offers.cars.history.display import HistoryReport
from hearth.offers.cars.history.flags import ExpectedPrice
from hearth.offers.cars.history.recalls import exact_recalls, recall_reader
from hearth.offers.cars.history.web import HistoryWeb
from hearth.offers.cars.render import render
from hearth.offers.cars.service import research

VIN = "1HGCM82653AZZ0001"
OTHER = "1HGCM82673AZZ0002"
SEEN = datetime(2026, 11, 24, 18, tzinfo=UTC)
LOT = f"https://auction.example.com/lot/{VIN}"
LISTING = "https://dealer.example.com/inventory/123"
REPORT = f"https://www.carfax.com/VehicleHistory/p/Report.cfx?partner=ABC&vin={VIN}"
RECALL = f"https://www.nhtsa.gov/recalls?vymm={VIN}"


async def replay(pages, *, limit=5, refused=(), expected_price=None, recall_body=None):
    calls, queries = [], []

    async def search(query, options):
        assert not options.scrape_top and not options.deep
        queries.append(query)
        results = tuple(
            SearchResult(url=url, title="Vehicle listing", snippet=VIN)
            for url in pages
            if url != REPORT
        )
        return SearchResponse(query=query, results=results)

    async def read(url):
        calls.append(url)
        body = pages[url]
        if url in refused:
            return Document(
                url=url, final_url=url, fetched_at=SEEN, status="blocked", http_status=403
            )
        return Document(url=url, final_url=url, fetched_at=SEEN, status="ok", markdown=body)

    async def recall(vin):
        assert vin == VIN
        return Document(
            url=RECALL,
            final_url=RECALL,
            fetched_at=SEEN,
            status="ok",
            http_status=200,
            markdown=recall_body or "Enter a VIN to look up unrepaired recalls.",
        )

    async def unexpected(target):
        raise AssertionError(target)

    query = CarQuery(kind="history", vin=VIN, make="Honda", limit=limit)
    report = await research(
        query,
        unexpected,
        families=(),
        history_web=HistoryWeb(search, read, recall),
        expected_price=expected_price,
    )
    assert isinstance(report, HistoryReport)
    return report, render(report, query), calls, queries


async def test_web_timeline_mileage_drop_and_free_report(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    pages = {
        LOT: (
            f"# 2003 Honda Accord\nVIN: {VIN}\nAuction date: 2020-01-02\n"
            "Odometer: 91,200 mi\nSold for $4,000\nLocation: Albany, NY\nTitle: Salvage"
        ),
        LISTING: (
            f"# 2003 Honda Accord\nVIN: {VIN}\nListed on: 2025-03-04\n"
            "Mileage: 85,000 miles\nAsking price: $8,900\nLocation: Miami, FL\n"
            f"Seller type: dealer\n[Free CARFAX Report]({REPORT})\n"
            f"## Similar vehicles\n## 2003 Honda Accord\nVIN: {OTHER}\n"
            "Mileage: 1,600 miles\n999 owners"
        ),
        REPORT: (
            f"# CARFAX Vehicle History Report\nVIN: {VIN}\n2 previous owners\n"
            "1 accident reported\n8 service history records\n"
            "Last reported odometer reading: 85,000 mi\nTitle brand: Rebuilt"
        ),
    }
    report, text, calls, queries = await replay(pages)
    assert queries == [f'"{VIN}"', f'"{VIN}" Honda']
    assert calls.count(REPORT) == 1
    assert report.web is not None
    assert report.web.vin_hits == 2 and report.web.pages_read == 2
    assert "Odometer decreased" in text and "Auction" in text and "Salvage" in text
    assert "no public record between 2020-01-02 and 2025-03-04" in text
    assert "2 states" in text and "85,000 mi" in text
    assert "2 owners" in text and "8 service records" in text and "Rebuilt" in text
    assert "1,600" not in text and "999" not in text
    assert text.index("2020-01-02 (auction date)") < text.index("2025-03-04 (listing date)")
    assert len(text) <= 2500


async def test_auction_flag_retained_when_timeline_is_limited(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    _, text, _, _ = await replay(
        {
            LISTING: f"VIN: {VIN}\nListed on: 2025-11-01\nAsking price: $11,000",
            LOT: f"VIN: {VIN}\nAuction date: 2021-01-01\nSold for $9,000",
        },
        limit=1,
    )
    assert "Auction appearance" in text
    assert "2021-01-01 (auction date)" in text
    assert "1 of 2" in text


@pytest.mark.parametrize("body", [None, f"VIN: {OTHER}\nMileage: 222 mi"])
async def test_no_verified_public_history(body):
    pages = {LISTING: body} if body else {}
    _, text, _, _ = await replay(pages)
    assert "No verified public vehicle history" in text
    assert "Absence of public records does not establish a clean history" in text
    assert "222 mi" not in text
    assert "opens the official lookup" in text


@pytest.mark.parametrize(
    "outcome", ["Sold for USD $14,000 on 03/06/2019", "Sold on 03/06/2019 for USD $14,000"]
)
async def test_price_and_date_on_auction_result_line(outcome):
    _, text, _, _ = await replay(
        {
            LOT: (
                f"# 2003 Honda Accord\n| VIN | {VIN} |\n| Odometer | 42,000 miles |\n"
                f"{outcome}\nPhotos (25)"
            ),
        }
    )
    assert "2019-03-06 (auction date)" in text
    assert "sold $14,000" in text and "42,000 mi" in text and "25 photos" in text


async def test_winning_bid_with_unmet_reserve_is_not_a_sale():
    _, text, _, _ = await replay(
        {
            LOT: f"VIN: {VIN}\nAuction date: 2020-01-02\nReserve not met\nWinning bid: $8,000",
        }
    )
    assert "bid $8,000" in text and "sold $8,000" not in text


async def test_matching_vin_in_recommendations_does_not_date_other_vehicle():
    _, text, _, _ = await replay(
        {
            LISTING: "# For sale\n$29,900\n150,000 mi\n## You may also like"
            f"\nAnother vehicle VIN: {VIN}",
        }
    )
    assert "No verified public vehicle history" in text
    assert "29,900" not in text and "150,000" not in text


@pytest.mark.parametrize(
    ("body", "open_count"),
    [
        (f"Enter your VIN, for example {VIN}. A result may say 0 open recalls.", None),
        (
            f"VIN: {VIN}\n1 unrepaired recall associated with this VIN\nNHTSA Recall Number 26V123",
            1,
        ),
        (f"VIN: {VIN}\n0 unrepaired recalls associated with this VIN", 0),
    ],
)
async def test_plain_get_requires_an_explicit_vehicle_result(body, open_count):

    async def read(vin):
        assert vin == VIN
        return Document(
            url=RECALL,
            final_url=RECALL,
            fetched_at=SEEN,
            status="ok",
            http_status=200,
            markdown=body,
        )

    result = await exact_recalls(read, VIN)
    assert result.open_count == open_count
    if open_count == 1:
        assert tuple(item.nhtsa_number for item in result.recalls) == ("26V123",)


async def test_lookup_observes_page_cap_and_stops_a_refusing_host(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    blocked = ("https://denied.example.com/lot/1", "https://denied.example.com/lot/2")
    sources = [*blocked, *(f"https://read{i}.example.com/lot/1" for i in range(7))]
    pages = dict.fromkeys(sources, f"VIN: {VIN}\nListed on: 2025-11-01")
    report, reply, calls, _ = await replay(pages, refused=(blocked[0],))
    assert calls == [blocked[0], *sources[2:7]]
    assert report.web is not None
    assert (report.web.attempts, report.web.pages_read, report.web.verified_pages) == (6, 5, 5)
    assert "Sources refused · denied.example.com" in reply
    assert report.coverage[0].url == "https://denied.example.com/"


async def test_listing_can_sponsor_another_public_report_publisher(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    address = "https://dealer.example.com/reports/12345"
    _, reply, calls, _ = await replay(
        {
            LISTING: f"VIN: {VIN}\n[Free vehicle history report]({address})",
            address: f"VIN: {VIN}\n2 owners\n5 service records",
        }
    )
    assert calls.count(address) == 1
    assert "2 owners · 5 service records" in reply


async def test_exact_recall_parses_two_separately_dated_records():
    async def read(_):
        return Document(
            url=RECALL,
            final_url=RECALL,
            fetched_at=SEEN,
            status="ok",
            http_status=200,
            markdown=f"""## 2003 Example
VIN: {VIN}
Recall data refreshed on Nov 24, 2026
2 Unrepaired Recalls associated with this VIN
### Oct 28, 2020
Manufacturer Recall Number 20TA02
NHTSA Recall Number 20V682
Recall Status Recall Incomplete
Summary
The pump can stop working. The dealer will replace it.
### Nov 4, 2021
Manufacturer Recall Number 21X10
NHTSA Recall Number 21V011
Recall Status Recall Incomplete
Summary
A bracket can crack.
""",
        )

    lookup = await exact_recalls(read, VIN)
    assert lookup.open_count == 2
    first, second = lookup.recalls
    assert first.date.isoformat() == "2020-10-28"
    assert first.manufacturer_number == "20TA02" and first.nhtsa_number == "20V682"
    assert first.status == "Recall Incomplete" and first.summary == "The pump can stop working."
    assert second.date.isoformat() == "2021-11-04" and second.nhtsa_number == "21V011"


async def test_listing_card_detail_badges_and_paywall_are_attributed(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    detail = "https://dealer.example.com/cars-for-sale/vehicle/12345"
    other = "https://market.example.com/listing/678"
    pages = {
        LISTING: f"## [2003 Honda Accord]({detail})\nVIN: {VIN}\n$12,500",
        detail: (
            f"# 2003 Honda Accord\nVIN: {VIN}\n## Vehicle History Report\n"
            f"No Accident or Damage Reported\nSingle Owner\n[View CARFAX Report]({REPORT})"
        ),
        other: (
            f"# 2003 Honda Accord\nVIN: {VIN}\n## Vehicle History Report\n"
            "2 previous owners\n1 accident reported by AutoCheck\nUse type: rental"
        ),
        REPORT: "# Purchase a report\nWe found 16 historical records for this vehicle\n$19.99",
    }
    report, reply, calls, _ = await replay(pages)
    assert calls.count(detail) == calls.count(REPORT) == 1
    assert report.free_reports[0].historical_records == 16
    assert report.free_reports[0].status == "paywall"
    assert "sources differ on owners" in reply
    badges = next(line for line in reply.splitlines() if line.startswith("Listing history"))
    assert "CARFAX" in badges and detail in badges and other in badges
    assert "no accident or damage reported" in badges
    assert "lists 16 records for this VIN" in reply and "open it from the" in reply


async def test_report_refusal_is_not_offered_as_a_browser_handoff(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    _, reply, calls, _ = await replay(
        {LISTING: f"VIN: {VIN}\n[CARFAX Report]({REPORT})", REPORT: ""},
        refused=(REPORT,),
    )
    assert calls.count(REPORT) == 1
    assert "Sources refused ·" in reply and "open it from" not in reply and REPORT not in reply


async def test_new_flags_use_listing_and_market_evidence(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    second = "https://other.example.com/inventory/456"
    market = Ref(
        source="estimate",
        url="https://market.example.com/estimate",
        read_at=SEEN,
        locator="Comparable asking prices",
    )
    cases = {
        LISTING: f"""# 2016 Honda Accord
VIN: {VIN}
Listed on: 2026-11-01
Mileage: 25,000 mi
Dealer name: Example Cars East
Location: Albany, NY
Asking price: $7,000
## Dealer Description
Sold as-is with a rebuilt salvage title. Frame damage and flood history reported.
""",
        second: f"""# 2016 Honda Accord
VIN: {VIN}
Listed on: 2026-11-11
Mileage: 26,000 mi
Dealer name: Example Cars South
Location: Miami, FL
Asking price: $9,000
## Dealer Description
No flood damage.
""",
    }
    report, text, _, _ = await replay(
        cases,
        expected_price=ExpectedPrice(usd=Decimal(10_000), refs=(market,)),
        recall_body=f"VIN: {VIN}\n1 unrepaired recall associated with this VIN",
    )
    flags = [item for item in report.timeline_notes if item.priority >= 90]
    assert any("2,600 mi/year" in item.text and item.refs[0].url == second for item in flags)
    assert any("10 days apart" in item.text and len(item.refs) == 2 for item in flags)
    description = next(item for item in flags if item.text.startswith("Dealer description"))
    assert all(
        word in description.text for word in ("as-is", "rebuilt", "salvage", "frame", "flood")
    )
    assert description.refs[0].url == LISTING
    assert any("30% below" in item.text and market in item.refs for item in flags)
    assert "Flag · 1 open recalls for this VIN" in text


@pytest.mark.parametrize("public_count", [None, 0])
async def test_recall_reader_uses_existing_hook_once_when_the_result_is_missing(
    monkeypatch, public_count
):
    calls = []

    class Engine:
        async def scrape(self, url, options):
            calls.append(("public", url))
            assert not options.fallback and not options.browser_recovery
            body = (
                f"VIN: {VIN}\n{public_count} unrepaired recalls associated with this VIN"
                if public_count is not None
                else "Official recalls lookup"
            )
            return Document(
                url=url,
                final_url=url,
                fetched_at=SEEN,
                status="ok",
                markdown=body,
            )

    class ExistingHook:
        def __init__(self, browser, *, requested_url):
            assert requested_url == RECALL

        async def __call__(self, url, options, public, deadline):
            assert any("official VIN lookup" in item for item in public.diagnostics.warnings)
            calls.append(("after-check", url))
            return SignedIn(
                document=public.model_copy(
                    update={
                        "tier": "connected_browser",
                        "markdown": f"VIN: {VIN}\n0 unrepaired recalls associated with this VIN",
                    }
                )
            )

    monkeypatch.setattr("hearth.offers.cars.history.recalls.AfterCheck", ExistingHook)
    result = await exact_recalls(recall_reader(Engine(), object()), VIN)
    expected = [("public", RECALL)]
    if public_count is None:
        expected.append(("after-check", RECALL))
    assert calls == expected and result.open_count == 0


async def test_recall_records_stop_at_another_vehicle():
    async def read(_):
        return Document(
            url=RECALL,
            final_url=RECALL,
            fetched_at=SEEN,
            status="ok",
            markdown=(
                f"VIN: {VIN}\n1 unrepaired recall associated with this VIN\n"
                f"VIN: {OTHER}\n1 unrepaired recall associated with this VIN\n"
                "NHTSA Recall Number 26V123"
            ),
        )

    lookup = await exact_recalls(read, VIN)
    assert lookup.open_count == 1 and not lookup.recalls


async def test_paywall_without_teaser_still_hands_off_to_the_listing(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.history.web._SPACING_S", 0)
    _, reply, _, _ = await replay(
        {
            LISTING: f"VIN: {VIN}\n[View CARFAX Report]({REPORT})",
            REPORT: "# Buy This Vehicle Report\nChoose a package\n$19.99",
        }
    )
    assert "free report: open it from the [listing page]" in reply
    assert "records for this VIN" not in reply and REPORT not in reply
