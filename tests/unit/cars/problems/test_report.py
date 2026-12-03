import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.daemon import offer_model, offer_reads
from hearth.models import Document
from hearth.offers.cars import service
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.problems import problem_years, render_problems
from hearth.offers.cars.problems.service import _span
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.service import CarArgumentError

STAMP = datetime(2026, 11, 26, tzinfo=UTC)
VIN = "000TEST023X000341"


def document(t, payload, status="ok", code=200):
    return Document(
        url=t.url,
        final_url=t.url,
        status=status,
        http_status=code,
        markdown=json.dumps(payload),
        fetched_at=STAMP,
    )


def overview(n, year):
    return {
        "meta": {
            "status": 200,
            "pagination": {"count": 1, "total": 1, "offset": 0, "nextUrl": None},
        },
        "results": [
            {
                "modelYear": year,
                "make": "Acme",
                "vehicleModel": "Comet",
                "investigationsCount": 1,
                "manufacturerCommunicationsCount": 4,
                "complaintsCount": n,
                "recallsCount": 0,
            }
        ],
    }


async def test_vin_uses_verified_year_neighbors_and_no_rereads(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    seen = []

    async def read(t):
        assert t.url not in seen
        seen.append(t.url)
        if t.source == "vpic":
            return document(
                t,
                {
                    "Count": 1,
                    "Results": [
                        {
                            "ErrorCode": "0",
                            "VIN": VIN,
                            "Make": "Acme",
                            "Model": "Comet",
                            "ModelYear": "2020",
                        }
                    ],
                },
            )
        if t.source in {"carcomplaints", "repairpal"}:
            return document(t, None, "blocked", 403)
        args = parse_qs(urlsplit(t.url).query)
        if "query" in args:
            y = int(args["query"][0].split()[0])
            return document(t, overview({2019: 0, 2020: 5, 2021: 2}[y], y))
        y = int(args["modelYear"][0])
        if t.source == "nhtsa_campaigns":
            return document(t, {"Count": 0, "results": []})
        cases = [
            {
                "odiNumber": 100 + i,
                "components": "POWER TRAIN",
                "dateComplaintFiled": "08/02/2025",
                "summary": "The car jerked during shifting."
                if i % 2
                else "The transmission slipped.",
                "crash": False,
                "fire": False,
                "numberOfDeaths": 0,
                "numberOfInjuries": 0,
                "products": [{"productYear": y, "productMake": "ACME", "productModel": "COMET"}],
            }
            for i in range({2019: 0, 2020: 5, 2021: 2}[y])
        ]
        return document(t, {"count": len(cases), "results": cases})

    report = await problem_years(CarQuery(kind="facts", vin=VIN), read)
    assert seen[0].startswith("https://vpic.")
    assert len(seen) == 1 + 9 + 2
    assert report.focus == 2020 and [y.year for y in report.years] == [2019, 2020, 2021]
    assert report.median == 2 and report.fewest == (2019,)
    (f,) = report.findings
    assert f.year == 2020 and f.above_twice_median and f.dominant and not f.matching_campaigns
    assert len({c.refs[0].locator for c in f.component.examples}) == 2
    text = render_problems(report)
    assert "CarComplaints refused" in text and "RepairPal refused" in text
    assert "2026-11-25 PT" in text and "no recall" in text.lower()
    assert len(text) < 1800 and "The car jerked during shifting" not in text


async def test_refused_host_stops_and_unsold_year_is_unknown(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    seen = []

    async def read(t):
        seen.append(t.url)
        return document(t, None, "blocked", 429)

    q = CarQuery(kind="facts", topic="complaints", years=(2022, 2022), make="Acme", model="Comet")
    report = await problem_years(q, read)
    assert len([u for u in seen if "api.nhtsa" in u]) == 1
    assert all(y.complaints is None and y.recalls is None for y in report.years)
    assert report.median is None and not report.fewest and not report.findings
    assert not report.years[-1].top


@pytest.mark.parametrize(
    ("bounds", "first", "last", "focus"),
    [
        (None, 2017, 2026, None),
        ((None, 2018), 2009, 2018, None),
        ((2019, None), 2019, 2026, None),
    ],
)
def test_year_selection(bounds, first, last, focus):
    span, selected = _span(bounds, 2026)
    assert (span[0], span[-1], selected) == (first, last, focus)


async def test_owner_quoting_a_dashboard_message_is_not_a_publisher_refusal(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0)

    async def read(t):
        if t.source == "nhtsa_vehicle":
            year = int(parse_qs(urlsplit(t.url).query)["query"][0].split()[0])
            return document(t, overview(1, year))
        if t.source == "nhtsa":
            year = parse_qs(urlsplit(t.url).query)["modelYear"][0]
            r = {
                "summary": "Dashboard displayed ACCESS DENIED. The engine stalled.",
                "odiNumber": 123,
                "dateComplaintFiled": "01/01/2025",
                "components": "ENGINE",
                "products": [{"productYear": year, "productMake": "Acme", "productModel": "Comet"}],
            }
            doc = document(t, {"count": 1, "results": [r]})
            return doc.model_copy(update={"markdown": "\n" + doc.markdown})
        if t.source == "nhtsa_campaigns":
            return document(t, {"Count": 0, "results": []})
        return document(t, None, "not_found", 404)

    result = await problem_years(
        CarQuery(kind="facts", topic="complaints", make="Acme", model="Comet", years=(2020, 2020)),
        read,
    )
    assert [r.complaints for r in result.years] == [1, 1, 1]
    assert all(r.recalls == 0 for r in result.years)
    assert "ACCESS DENIED" not in result.model_dump_json()


async def test_shared_trim_route_still_checks_base_product_and_compares_all_years(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0)

    async def read(t):
        args = parse_qs(urlsplit(t.url).query)
        if t.source == "nhtsa_vehicle":
            y = int(args["query"][0].split()[0])
            body = overview(2, y)
            body["results"][0].update(vehicleModel="COMET SE", artemisId=334)
            return document(t, body)
        if t.source == "nhtsa":
            assert args["model"] == ["comet se"]
            record = {
                "odiNumber": 123,
                "components": "POWER TRAIN",
                "dateComplaintFiled": "01/02/2025",
                "products": [
                    {
                        "productYear": args["modelYear"][0],
                        "productMake": "ACME",
                        "productModel": "COMET",
                    }
                ],
            }

            def variant(odi, name):
                return record | {
                    "odiNumber": odi,
                    "products": [record["products"][0] | {"productModel": name}],
                }

            return document(
                t,
                {
                    "count": 4,
                    "results": [
                        record,
                        variant(123, "COMET SE"),
                        variant(124, "COMET SE"),
                        variant(125, "COMET EV"),
                    ],
                },
            )
        if t.source == "nhtsa_campaigns":
            assert args["model"] == ["comet"]
            return document(t, {"Count": 0, "results": []})
        return document(t, None, "not_found", 404)

    q = CarQuery(kind="listings", make="Acme", model="Comet")
    report = await problem_years(q, read)
    assert len(report.years) == 10 and len(report.fewest) == 10
    assert all(
        r.complaints == 2 and r.top[0].count == 2 and r.lookup_model == "COMET SE"
        for r in report.years
    )
    assert len(render_problems(report)) < 1800


def _series(t):
    """Synthetic NHTSA answers for every model year of Acme Comet, or None for other pages."""
    args = parse_qs(urlsplit(t.url).query)
    if "query" in args:
        return document(t, overview(1, int(args["query"][0].split()[0])))
    if "complaintsByVehicle" in t.url:
        year = args["modelYear"][0]
        product = {"productYear": year, "productMake": "ACME", "productModel": "COMET"}
        record = {"odiNumber": 7, "components": "ENGINE", "products": [product]}
        return document(t, {"count": 1, "results": [record | {"dateComplaintFiled": "01/02/2025"}]})
    if "recallsByVehicle" in t.url:
        return document(t, {"Count": 0, "results": []})
    return None


async def test_problem_series_reads_every_requested_year_within_its_own_budget(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    monkeypatch.setattr(offer_reads, "_SPACING_S", 0.0)
    hosts: Counter[str] = Counter()

    class Engine:
        async def scrape(self, url, options):
            hosts[urlsplit(url).hostname] += 1
            t = SimpleNamespace(url=url)
            return _series(t) or document(t, None, "not_found", 404)

    def ask(years):
        q = CarQuery(kind="facts", topic="problems", make="Acme", model="Comet", years=years)
        return offer_model.model_reply(q, Engine(), require_providers(), json_output=True)

    reply = await ask((2009, 2018))
    report = json.loads(reply.text)
    assert [y["year"] for y in report["years"]] == list(range(2009, 2019))
    assert all(y["complaints"] == 1 and y["recalls"] == 0 for y in report["years"])
    assert report["unreached"] == []
    # One request per model year per data set on the official service; two elsewhere.
    assert hosts["api.nhtsa.gov"] == 30
    assert all(count <= 2 for host, count in hosts.items() if host != "api.nhtsa.gov")
    with pytest.raises(CarArgumentError, match="at most 12 model years"):
        await ask((2005, 2018))


async def test_years_past_the_call_deadline_are_reported_not_reached(monkeypatch):
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    never = asyncio.Event()

    async def read(t):
        args = parse_qs(urlsplit(t.url).query)
        year = args.get("modelYear") or [args.get("query", ["0"])[0].split()[0]]
        if int(year[0]) >= 2012:
            await never.wait()
        return _series(t) or document(t, None, "not_found", 404)

    q = CarQuery(kind="facts", topic="problems", make="Acme", model="Comet", years=(2009, 2018))
    deadline = asyncio.get_running_loop().time() + 0.5
    report = await problem_years(q, read, deadline=deadline)
    assert [y.year for y in report.years] == [2009, 2010, 2011]
    assert report.unreached == tuple(range(2012, 2019))
    assert "Not reached · 2012-2018 (call deadline)" in render_problems(report)


async def test_problem_replies_explain_conflicting_counts_and_hide_unused_legend(
    monkeypatch,
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)

    async def read(t):
        if t.source == "nhtsa_vehicle":
            return document(t, overview(3, 2020))
        if t.source == "nhtsa_campaigns":
            return document(t, {"Count": 0, "results": []})
        if "/complaints/" in t.url:
            return document(t, {"count": 0, "results": []})
        return document(t, None, "not_found", 404)

    report = await problem_years(
        CarQuery(kind="facts", make="Acme", model="Comet", years=(2020, 2020)),
        read,
    )
    answer = render_problems(report)
    assert "†" not in answer
    assert "exact-model ODI reports. — unavailable." not in answer
    assert "[page 3]" not in answer
    assert "3 on NHTSA overview" in answer
