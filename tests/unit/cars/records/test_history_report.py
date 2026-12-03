import json
from datetime import UTC, datetime

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.enthusiast._lots import AUTOAUCTIONHISTORY, BIDCARS
from hearth.offers.cars.history_report import history_report, render_history
from hearth.offers.cars.marketplaces import PROVIDERS as marketplace_sources
from hearth.offers.cars.official import PROVIDERS
from hearth.offers.cars.registry import require_providers

VIN = "1HGCM82653AZZ0001"
SEEN = datetime(2026, 11, 24, 18, tzinfo=UTC)
LOT = f"https://bid.cars/en/lot/1-12345678/2003-Honda-Accord-{VIN}"


async def test_one_report_scopes_counts_and_distinguishes_hidden_bid(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    query = CarQuery(kind="history", urls=(LOT,), limit=1)
    reads = []

    async def read(t):
        reads.append(t.url)
        if t.url == LOT:
            body = (
                f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 12345678\nAuction: Copart\n"
                "Location: Albany, NY\nAuction date: 2020-01-02\nTitle: Salvage\n"
                "Final bid: Hidden\n\n## Similar lots\nFinal bid $9,000"
            )
        elif t.source == "vpic":
            body = json.dumps(
                {
                    "Count": 1,
                    "Results": [
                        {
                            "VIN": VIN,
                            "ErrorCode": "0",
                            "ModelYear": "2003",
                            "Make": "Honda",
                            "Model": "Accord",
                            "Series": "Example",
                            "PlantCity": "Example City",
                        }
                    ],
                }
            )
        elif "/recalls/" in t.url:
            body = (
                "# 2003 Honda Accord recalls\nNHTSA lists 4 model-year campaigns.\n"
                "## 25V123456 · SEAT BELTS"
            )
        elif "/complaints/" in t.url:
            body = json.dumps(
                {
                    "count": 3,
                    "results": [
                        {
                            "odiNumber": str(i + 1),
                            "components": c,
                            "dateComplaintFiled": "01/01/2020",
                        }
                        for i, c in enumerate(("STEERING", "STEERING", "BRAKES"))
                    ],
                }
            )
        else:
            return Document(url=t.url, final_url=t.url, fetched_at=SEEN, status="blocked")
        return Document(url=t.url, final_url=t.url, fetched_at=SEEN, status="ok", markdown=body)

    report = await history_report(query, read, families=(*PROVIDERS, BIDCARS))
    text = render_history(report, query)
    assert "12345678" in text and "Salvage" in text and "Hidden" in text and "9,000" not in text
    assert text.index("Auction past") < text.index("Identity")
    assert "Example City" in text and "Example" in text
    assert "4 model-year campaigns" in text and "3 reports" in text and "STEERING (2)" in text
    assert "BRAKES" not in text and "VIN repair status unknown" in text
    assert "refused" in text and "$49.99" in text and "$29.99" in text and "liens" in text
    assert len(text) < 2100 and len(reads) <= 8
    assert not any("carfax" in u or "autocheck" in u for u in reads)


async def test_vin_only_rereads_address_and_rejects_changed_subject():
    query = CarQuery(kind="history", urls=(LOT,))
    visits = []
    echoed = VIN

    async def read(t):
        visits.append(t.url)
        assert t.url == LOT
        return Document(
            url=t.url,
            final_url=t.url,
            fetched_at=SEEN,
            status="ok",
            markdown=(
                f"# 2003 Honda Accord\nVIN: {echoed}\nLot: 12345678\n"
                "Auction: Copart\nAuction date: 2020-01-02\nFinal bid: Hidden"
            ),
        )

    await history_report(query, read, families=(BIDCARS,))
    vin_only = CarQuery(kind="history", vin=VIN)
    again = await history_report(vin_only, read, families=(BIDCARS,))
    assert "12345678" in render_history(again, vin_only)
    echoed = "1HGCM82673AZZ0002"
    changed = await history_report(vin_only, read, families=(BIDCARS,))
    assert visits == [LOT] * 3 and not changed.rows
    assert "12345678" not in render_history(changed, vin_only)


async def test_vin_only_discovers_public_archive_requires_exact_vin(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    base = "https://autoauctionhistory.com/"
    lot = base + "automobile/honda/accord/abcd1234-honda_accord/"
    other = base + "automobile/honda/accord/abcd5678-honda_accord/"
    q = CarQuery(kind="history", vin=VIN)
    seen = []

    async def read(t):
        seen.append(t.url)
        if t.url == base:
            md = f"[{VIN}]({lot})\n[Other car]({other})"
        else:
            assert t.url == lot
            md = (
                f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 23456789\nAuction: IAA\n"
                "Title: Rebuilt\nAuction date: 2023-04-05"
            )
        return Document(url=t.url, final_url=t.url, status="ok", markdown=md, fetched_at=SEEN)

    report = await history_report(q, read, families=(AUTOAUCTIONHISTORY,))
    reply = render_history(report, q)
    assert seen == [base, lot]
    assert "23456789" in reply and "Rebuilt" in reply and "Auction past" in reply


async def test_invalid_checksum_no_automatic_join_or_free_clean_history():
    q = CarQuery(kind="history", vin="1HGCM82613AZZ0001")

    async def refuse(t):
        assert t.source == "vpic"
        return Document(url=t.url, final_url=t.url, status="blocked", fetched_at=SEEN)

    report = await history_report(q, refuse, families=(*PROVIDERS, BIDCARS))
    text = render_history(report, q)
    assert "checksum" in text and "refused" in text and "unverified" in text
    assert not report.rows and len(report.coverage) == 1


async def test_model_only_never_treats_an_empty_public_response_as_a_count(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    q = CarQuery(kind="history", make="Example", model="Demo", years=(2015, 2015))

    async def read(t):
        body = '{"count":0,"results":[]}' if "/complaints/" in t.url else ""
        return Document(url=t.url, final_url=t.url, status="ok", markdown=body, fetched_at=SEEN)

    result = await history_report(q, read, families=PROVIDERS)
    text = render_history(result, q)
    assert "2015 Example Demo" in text and "0 reports" in text
    assert "0 model-year campaigns" not in text and "Paid reports" not in text


async def test_conflicting_year_make_and_model_on_same_vin_cannot_brand_subject():
    q = CarQuery(kind="history", urls=(LOT,), vin=VIN)

    async def read(t):
        if t.source == "vpic":
            body = json.dumps(
                {
                    "Count": 1,
                    "Results": [
                        {
                            "VIN": VIN,
                            "ErrorCode": "0",
                            "ModelYear": "2003",
                            "Make": "Ford",
                            "Model": "Focus",
                        }
                    ],
                }
            )
        elif t.url == LOT:
            body = (
                f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 12345678\nAuction: Copart\n"
                "Auction date: 2020-01-02\nTitle: Salvage"
            )
        else:
            raise AssertionError(t.url)
        return Document(url=t.url, final_url=t.url, status="ok", markdown=body, fetched_at=SEEN)

    report = await history_report(q, read, families=(PROVIDERS[0], BIDCARS))
    reply = render_history(report, q)
    assert "Ford Focus" in reply and "conflicting vehicle identity" in reply
    assert "Title brand" not in reply and "12345678" not in reply


async def test_listing_badges_are_bound_to_the_exact_public_card():
    url = "https://www.autotrader.com/cars-for-sale/vehicle/123456789"
    q = CarQuery(kind="history", urls=(url,))
    md = (
        f"# Used 2003 Honda Accord\nVIN: {VIN}\n$5,200\n1 owner\nNo accidents reported\n"
        "Use type: rental\n3 service records\n1 open safety recall\n"
        "## Similar vehicles\nUse type: commercial\n97 service records"
    )

    async def read(t):
        assert t.url == url
        return Document(url=url, final_url=url, status="ok", markdown=md, fetched_at=SEEN)

    provider = next(p for p in marketplace_sources if p.key == "autotrader")
    report = await history_report(q, read, families=(provider,))
    text = render_history(report, q)
    assert "owners 1" in text and "No accidents reported" in text
    assert "use rental" in text and "3 service records" in text and "open recall" in text
    assert "commercial" not in text and "97 service" not in text


async def test_cold_vin_history_reads_vpic():
    q = CarQuery(kind="history", vin="000TEST023X000341")
    visited = []

    async def read(target):
        visited.append((target.source, target.url))
        return Document(url=target.url, final_url=target.url, status="blocked", fetched_at=SEEN)

    report = await history_report(q, read, families=require_providers())
    assert visited and visited[0] == (
        "vpic",
        f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{q.vin}?format=json",
    )
    assert any(c.source == "vpic" and c.status == "refused" for c in report.coverage)


async def test_vin_prefers_confirmed_marketplace_detail_and_reuses_the_decode(monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    detail = f"https://www.truecar.com/used-cars-for-sale/listing/{VIN}/"
    seen = []

    async def read(t):
        seen.append(t.url)
        if t.source == "vpic":
            body = json.dumps(
                {
                    "Count": 1,
                    "Results": [
                        {
                            "VIN": VIN,
                            "ErrorCode": "0",
                            "ModelYear": "2003",
                            "Make": "Honda",
                            "Model": "Accord",
                        }
                    ],
                }
            )
        elif t.url == detail:
            body = (
                f"# 2003 Honda Accord EX\nVIN: {VIN}\n"
                "$9,500\nMileage: 49,000 miles\nAlbany, NY\nNo Accidents"
            )
        else:
            return Document(url=t.url, final_url=t.url, fetched_at=SEEN, status="not_found")
        return Document(url=t.url, final_url=t.url, fetched_at=SEEN, status="ok", markdown=body)

    providers = tuple(p for p in require_providers() if p.key in {"truecar", "vpic"})
    report = await history_report(CarQuery(kind="history", vin=VIN), read, families=providers)
    assert detail in seen
    subject = getattr(report, "subject", None)
    assert subject is not None
    fields = {c.field: c.value for c in subject.claims}
    assert (fields["year"], fields["miles"], fields["ask_usd"]) == (2003, 49000, 9500)
