"""A service bulletin applies only to the identified NHTSA model-year configuration."""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.unit.cars.problems.test_report import document, overview

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.problems.bulletins import BULLETINS, BulletinQuery
from hearth.offers.cars.problems.service import problem_years, read_budget


def test_bulletins_select_the_linked_record_for_the_requested_model_year() -> None:
    q = BulletinQuery(
        **CarQuery(
            kind="facts", topic="complaints", make="Toyota", model="Camry", years=(2020, 2020)
        ).model_dump(),
        vehicle_id=321,
        component="SERVICE BRAKES",
    )
    (t,) = BULLETINS.targets(q)
    record = {
        "nhtsaIdNumber": "10999001",
        "manufacturerCommunicationNumber": "T-SB-0042-22",
        "summary": "Some vehicles may show a brake warning. DTC C1234 may be stored.",
        "associatedDocuments": "https://api.nhtsa.gov/safetyIssues/byNhtsaId?nhtsaId=10999001&filter=issueType&filterValue=manufacturerCommunications",
    }
    second = {**record, "nhtsaIdNumber": 10999002, "summary": "An engine noise may occur at idle."}
    raw = {
        "vehicleId": 321,
        "trim": "EX",
        "make": "TOYOTA",
        "vehicleModel": "CAMRY",
        "modelYear": 2020,
        "safetyIssues": {
            "manufacturerCommunications": [
                record,
                second,
                {**record, "summary": "Obsolete bulletin."},
            ]
        },
    }

    def parse(model: str) -> list[str]:
        payload = json.dumps({"meta": {"status": 200}, "results": [{**raw, "vehicleModel": model}]})
        doc = Document(
            url=t.url,
            final_url=t.url,
            status="ok",
            markdown=payload,
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        return [
            str(c.value)
            for r in BULLETINS.parse(q, t, doc).rows
            for c in r.claims
            if c.field == "service_bulletin"
        ]

    assert parse("CAMRY") == [record["summary"], second["summary"]]
    assert parse("COROLLA") == []


async def test_other_record_views_do_not_request_bulletins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0.0)
    query = CarQuery(kind="facts", topic="problems", make="Acme", model="Comet", years=(2020, 2021))
    extra_reads = set()

    async def read(t: ReadTarget) -> Document:
        if t.source == "nhtsa_vehicle":
            year = int(parse_qs(urlsplit(t.url).query)["query"][0].split()[0])
            payload = overview(0, year)
            payload["results"][0]["vehicleId"] = year
            return document(t, payload)
        if t.source in {"nhtsa_campaigns", "nhtsa"}:
            return document(t, {"Count": 0, "count": 0, "results": []})
        extra_reads.add(t.source)
        return document(t, None, "not_found", 404)

    for view in ("recalls", "complaints", "investigations"):
        await problem_years(query, read, view=view)
        assert read_budget(query, view=view) == {"api.nhtsa.gov": 6}
    assert "nhtsa_bulletins" not in extra_reads
