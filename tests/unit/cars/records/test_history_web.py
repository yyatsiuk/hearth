"""Synthetic replays for the public VIN workflow."""

from datetime import UTC, datetime

import pytest

from hearth.cars.contracts import CarQuery
from hearth.cars.history.display import HistoryReport
from hearth.cars.history.reports import exact_recalls
from hearth.cars.history.web import HistoryWeb
from hearth.cars.render import render
from hearth.cars.service import research
from hearth.models import Document, SearchResponse, SearchResult

VIN = "VINREMOVED0000000"
OTHER = "VINREMOVED0000000"
SEEN = datetime(2026, 11, 24, 18, tzinfo=UTC)
LOT = f"https://auction.example.com/lot/{VIN}"
LISTING = "https://dealer.example.com/inventory/123"
REPORT = f"https://www.carfax.com/VehicleHistory/p/Report.cfx?partner=ABC&vin={VIN}"
RECALL = f"https://www.nhtsa.gov/recalls?vin={VIN}"


async def replay(pages, *, limit=5, refused=()):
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
            markdown="Enter a VIN to look up unrepaired recalls.",
        )

    async def unexpected(target):
        raise AssertionError(target)

    query = CarQuery(kind="history", vin=VIN, make="Honda", limit=limit)
    report = await research(
        query, unexpected, families=(), history_web=HistoryWeb(search, read, recall)
    )
    assert isinstance(report, HistoryReport)
    return report, render(report, query), calls, queries


async def test_web_timeline_mileage_drop_and_free_report(monkeypatch):
    monkeypatch.setattr("hearth.cars.history.web._SPACING_S", 0)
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
    monkeypatch.setattr("hearth.cars.history.web._SPACING_S", 0)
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
    assert "VIN form" in text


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
        (f"VIN: {VIN}\n1 open recall\n26V123456", 1),
        (f"VIN: {VIN}\n0 unrepaired recalls", 0),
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
        assert result.campaigns == ("26V123456",)


async def test_lookup_observes_page_cap_and_stops_a_refusing_host(monkeypatch):
    monkeypatch.setattr("hearth.cars.history.web._SPACING_S", 0)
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
    monkeypatch.setattr("hearth.cars.history.web._SPACING_S", 0)
    address = "https://dealer.example.com/reports/12345"
    _, reply, calls, _ = await replay(
        {
            LISTING: f"VIN: {VIN}\n[Free vehicle history report]({address})",
            address: f"VIN: {VIN}\n2 owners\n5 service records",
        }
    )
    assert calls.count(address) == 1
    assert "2 owners · 5 service records" in reply
