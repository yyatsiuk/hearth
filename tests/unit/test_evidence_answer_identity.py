"""`/v1/evidence`: each reading is the page of the address it is listed under."""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.config import EvidenceEarlySettings
from hearth.models import SearchOptions
from hearth.tools.requests import EvidenceAnswer, EvidenceRequest
from tests.unit.test_evidence_answer import ENGINES, TimedEngine, daemon
from tests.unit.test_evidence_answer import ListBackend as _Backend

RENO = "https://trips.example.com/trip.txt?stop=Reno&stop=Boise"
BOISE = "https://trips.example.com/trip.txt?stop=Boise&stop=Reno"


class _Listings(_Backend):
    """Each engine answers its own list of full addresses after its own delay."""

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        delay, urls = self.lists[engine]
        await asyncio.sleep(delay)
        results: list[dict[str, Any]] = [
            {"url": url, "title": url, "content": "", "engines": [engine], "positions": [rank]}
            for rank, url in enumerate(urls, start=1)
        ]
        return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


@pytest.mark.slow
async def test_the_other_order_of_a_repeated_parameter_is_read_and_cited_as_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The first two engines rank Reno to Boise first; the last lifts Boise to Reno above it.
    backend = _Listings(
        {"one": (0.0, [RENO, BOISE]), "two": (0.05, [RENO, BOISE]), "slow": (0.4, [BOISE])}
    )
    engine = TimedEngine()
    body = EvidenceRequest(
        cwd=str(tmp_path),
        query="question",
        options=SearchOptions(engines=ENGINES),
        pages=2,
        wait_s=3,
    )
    async with (
        daemon(monkeypatch, engine, EvidenceEarlySettings(), backend) as connect,
        connect() as http,
    ):
        response = await http.post("/v1/evidence", json=body.model_dump(mode="json"))
        assert response.status_code == 200, response.text
    reply = EvidenceAnswer.model_validate(response.json())
    assert [r.url for r in reply.search.results] == [BOISE, RENO]
    assert [p.url for p in reply.pages] == [BOISE, RENO]
    for read in reply.pages:
        assert read.document is not None and read.document.markdown == "Read " + read.url
    assert sorted(engine.started) == sorted([RENO, BOISE])
