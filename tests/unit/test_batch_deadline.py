"""A single slow member must not swallow the rest of a batch."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon import batch
from hearth.daemon import client as wire
from hearth.daemon.batch import batch_scrape
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.schemas import BatchRequest
from hearth.models import Document, ScrapeOptions
from hearth.read_timing import timing_scope
from tests.support.fake_engine import FakeEngine
from tests.unit.test_review_service import service_client

URLS = ("https://fast.test/one", "https://slow.test/two", "https://blocked.test/three")
QUEUED = "https://paced.test/four"


def document(url: str, *, blocked: bool = False) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="blocked" if blocked else "ok",
        markdown="" if blocked else "The fixture's complete reading.",
        fetched_at=datetime.now(UTC),
    )


class MixedReads(FakeEngine):
    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        if url in {URLS[1], QUEUED}:
            timing = timing_scope.get()
            assert timing
            with (timing.site if url == URLS[1] else timing.reader).measure():
                await asyncio.sleep(2)
        return document(url, blocked=url == URLS[2])

    async def close(self) -> None:
        pass


async def test_batch_keeps_results_in_order_at_the_call_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.1)
    async with asyncio.timeout(1):
        docs = await batch_scrape(
            MixedReads(),
            BatchRequest(cwd=str(tmp_path), urls=(*URLS, QUEUED)),
            Settings(),
        )
    assert [d.url for d in docs] == [*URLS, QUEUED]
    assert [d.status for d in docs] == ["ok", "error", "blocked", "error"]
    assert docs[1].block and docs[1].block.kind == "timeout"
    assert "reader" in docs[1].block.evidence and "site" in docs[1].block.evidence
    assert docs[3].block and docs[3].block.kind == "not_started"


async def test_installed_batch_reply_keeps_completed_pages_on_the_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.15)
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with (
        service_client(monkeypatch, tmp_path, MixedReads(), settings) as client,
        asyncio.timeout(2),
    ):
        response = await client.post(
            "/v1/reply/tools/batch_scrape",
            json={"cwd": str(tmp_path), "arguments": {"urls": list(URLS)}},
        )
    assert response.status_code == 200, response.text
    reply = Reply.model_validate(response.json())
    assert reply.failed
    assert "The fixture's complete reading." in reply.text and "timeout" in reply.text
    assert [reply.text.index(url) for url in URLS] == sorted(reply.text.index(url) for url in URLS)


class PartialStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"[2," + document(URLS[2], blocked=True).model_dump_json().encode() + b"]\n"
        doc = document(URLS[0]).model_copy(update={"markdown": "A line\u2028and its continuation."})
        yield b"[0," + doc.model_dump_json().encode() + b"]\n"
        raise httpx.ReadTimeout("client wait expired")


async def test_client_retains_streamed_members_when_its_reply_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def ensure() -> None:
        pass

    monkeypatch.setattr(wire, "ensure_running", ensure)

    def response(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Accept") == "application/x-ndjson"
        return httpx.Response(
            200, headers={"Content-Type": "application/x-ndjson"}, stream=PartialStream()
        )

    service = wire.ServiceClient()
    await service._http.aclose()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(response), base_url="http://hearth", timeout=130
    ) as client:
        service._http = client
        docs = await service.batch(BatchRequest(cwd=str(tmp_path), urls=URLS))
    assert [d.status for d in docs] == ["ok", "error", "blocked"]
    assert docs[0].markdown == "A line\u2028and its continuation."
    assert (
        docs[1].error == "The batch reply did not finish in 130 s. Received 1 of 3 page readings."
    )


async def test_new_batch_client_accepts_the_older_json_array(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def ensure() -> None:
        pass

    monkeypatch.setattr(wire, "ensure_running", ensure)
    service = wire.ServiceClient()
    await service._http.aclose()
    expected = tuple(document(url) for url in URLS)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=[doc.model_dump(mode="json") for doc in expected])
        ),
        base_url="http://hearth",
    ) as client:
        service._http = client
        assert await service.batch(BatchRequest(cwd=str(tmp_path), urls=URLS)) == expected
