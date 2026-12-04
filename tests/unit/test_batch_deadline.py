"""A single slow member must not swallow the rest of a batch."""

import asyncio
import json
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon import app as app_module
from hearth.daemon import batch
from hearth.daemon import client as wire
from hearth.daemon.batch import batch_scrape
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA, BATCH_ROW
from hearth.daemon.batch_recovery import read_rendered_batch
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
from hearth.reading.timing import timing_scope
from hearth.tools.reply import Reply
from hearth.tools.requests import BatchRequest, Health
from tests.support.fake_engine import FakeEngine
from tests.unit.test_batch_output_files import service_client

URLS = ("https://fast.test/one", "https://slow.test/two", "https://blocked.test/three")
QUEUED = "https://paced.test/four"


async def test_shutdown_cancels_pending_batch_before_closing_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_module, "create_engine", lambda *a, **kw: FakeEngine())
    service = app_module.Service(Settings())
    started, release = asyncio.Event(), asyncio.Event()

    async def unfinished() -> Document:
        started.set()
        await release.wait()
        return document(URLS[0])

    read = asyncio.create_task(unfinished())
    service.batch_tasks.add(read)
    await started.wait()
    # Let an uncancelled batch finish on the next loop turn so the broken close can return.
    asyncio.get_running_loop().call_soon(release.set)
    await service.close()
    assert read.cancelled()


async def test_shutdown_closes_engine_and_cache_when_an_earlier_closer_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_module, "create_engine", lambda *a, **kw: FakeEngine())
    service = app_module.Service(Settings())
    engine = AsyncMock(wraps=service.engine.close)
    cache = AsyncMock(wraps=service.cache.close)
    monkeypatch.setattr(service.engine, "close", engine)
    monkeypatch.setattr(service.cache, "close", cache)
    monkeypatch.setattr(service.jobs, "close", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await service.close()
    engine.assert_awaited_once()
    cache.assert_awaited_once()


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
                await self.stall()
        return document(url, blocked=url == URLS[2])

    async def stall(self) -> None:
        await asyncio.sleep(2)

    async def close(self) -> None:
        pass


class HeldReads(MixedReads):
    """The slow and queued pages never answer: only the batch deadline ends them."""

    async def stall(self) -> None:
        await asyncio.Event().wait()


# Far beyond any real test run, so the real clock never reaches it.
BATCH_LIMIT = 3600.0
# One phase of a test that deadlocks fails after this long. Nothing else waits on real time.
DEADLOCK_S = 30


class BatchDeadline:
    """The batch limit arrives when the test says, never because the machine was slow.

    The running loop's clock is the real one plus an offset. The limit is set far away, the
    call runs, and once `retained` pages have been handed to the collector the offset jumps past
    the limit. Every deadline the batch derived from the loop clock expires at that moment, and
    no real time is needed for the pages that finished before it.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, retained: int) -> None:
        self.offset = 0.0
        self._saved = 0
        self._reached = asyncio.Event()
        loop = asyncio.get_running_loop()
        real = loop.time
        monkeypatch.setattr(loop, "time", lambda: real() + self.offset)
        monkeypatch.setattr(batch, "BATCH_LIMIT_S", BATCH_LIMIT)
        save = batch._save

        async def counted(*args: Any, **kwargs: Any) -> Document:
            doc = await save(*args, **kwargs)
            self._saved += 1
            if self._saved >= retained:
                self._reached.set()
            return doc

        monkeypatch.setattr(batch, "_save", counted)

    async def trip[T](self, call: Awaitable[T]) -> T:
        task = asyncio.ensure_future(call)
        reached = asyncio.ensure_future(self._reached.wait())
        try:
            await asyncio.wait(
                {task, reached}, timeout=DEADLOCK_S, return_when=asyncio.FIRST_COMPLETED
            )
            assert reached.done(), "the batch did not retain the immediate pages before it ended"
            self.offset += BATCH_LIMIT + 1
            async with asyncio.timeout(DEADLOCK_S):
                return await task
        finally:
            task.cancel()
            reached.cancel()


async def test_batch_keeps_results_in_order_at_the_call_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    deadline = BatchDeadline(monkeypatch, retained=2)
    docs = await deadline.trip(
        batch_scrape(
            HeldReads(),
            BatchRequest(cwd=str(tmp_path), urls=(*URLS, QUEUED)),
            Settings(),
        )
    )
    assert [d.url for d in docs] == [*URLS, QUEUED]
    assert [d.status for d in docs] == ["ok", "error", "blocked", "error"]
    assert docs[1].block and docs[1].block.kind == "timeout"
    assert "reader" in docs[1].block.evidence and "site" in docs[1].block.evidence
    assert docs[3].block and docs[3].block.kind == "not_started"


async def test_unreached_page_names_its_queue_in_this_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Pages waiting for their host's turn behind this batch's own pages on that host.
    urls = ("https://fast.test/one", QUEUED, "https://paced.test/five")
    deadline = BatchDeadline(monkeypatch, retained=2)
    docs = await deadline.trip(
        batch_scrape(HeldReads(), BatchRequest(cwd=str(tmp_path), urls=urls), Settings())
    )
    assert [d.status for d in docs] == ["ok", "error", "ok"]
    assert docs[1].block and docs[1].block.kind == "not_started"
    assert docs[1].block.suggestion == (
        "Read it again in a separate call or a smaller batch: 2 of this batch's 3 addresses "
        "are on paced.test, and hearth spaces requests to one host."
    )


@pytest.mark.parametrize("stream", [False, True])
async def test_installed_batch_reply_keeps_completed_pages_on_the_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stream: bool
) -> None:
    # The fast and the blocked page are retained, then the limit arrives.
    deadline = BatchDeadline(monkeypatch, retained=2)
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, HeldReads(), settings) as client:
        response = await deadline.trip(
            client.post(
                "/v1/reply/tools/batch_scrape",
                json={"cwd": str(tmp_path), "arguments": {"urls": list(URLS)}},
                headers={"Accept": BATCH_REPLY_MEDIA} if stream else None,
            )
        )
    assert response.status_code == 200, response.text
    if stream:
        assert response.headers.get("Content-Type") == BATCH_REPLY_MEDIA
        reply = await read_rendered_batch(response)
        assert "transfer ended" not in reply.text
    else:
        reply = Reply.model_validate(response.json())
    # One page was read: the call succeeds and names the pages that were not.
    assert not reply.failed
    assert "The fixture's complete reading." in reply.text and "timeout" in reply.text
    assert [reply.text.index(url) for url in URLS] == sorted(reply.text.index(url) for url in URLS)


@pytest.mark.parametrize("stream", [False, True])
async def test_installed_batch_reply_fails_only_when_no_page_was_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stream: bool
) -> None:
    # Only the blocked page is retained before the limit arrives.
    deadline = BatchDeadline(monkeypatch, retained=1)
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, HeldReads(), settings) as client:
        response = await deadline.trip(
            client.post(
                "/v1/reply/tools/batch_scrape",
                json={"cwd": str(tmp_path), "arguments": {"urls": list(URLS[1:])}},
                headers={"Accept": BATCH_REPLY_MEDIA} if stream else None,
            )
        )
    reply = await read_rendered_batch(response) if stream else Reply.model_validate(response.json())
    assert reply.failed and URLS[2] in reply.text and "blocked" in reply.text.lower()
    # The blocked page answered before the limit, so it is reported as blocked, not unreached.
    assert "Status: BLOCKED" in reply.text and "not_started" not in reply.text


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


async def test_mcp_batch_recovers_two_complete_pages_after_the_wire_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CutReply(httpx.AsyncByteStream):
        async def __aiter__(self):
            header = {"urls": URLS, "max_chars_each": 8000, "query": None}
            yield json.dumps(header).encode() + b"\n"
            for index in (2, 0):
                doc = document(URLS[index]).model_copy(update={"markdown": f"Reading {index}."})
                yield BATCH_ROW.dump_json((index, doc)) + b"\n"
            yield b"[1,"
            raise httpx.RemoteProtocolError("fixture transport cut")

    def response(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/reply/tools/batch_scrape"
        media = BATCH_REPLY_MEDIA
        assert request.headers["Accept"] == media
        return httpx.Response(200, headers={"Content-Type": media}, stream=CutReply())

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1)

    def local_http(self: wire.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.MockTransport(response), base_url="http://test"
        )

    monkeypatch.setattr(wire, "ensure_running", ready)
    monkeypatch.setattr(wire.ServiceClient, "__init__", local_http)
    call = await mcp_server.server.call_tool("batch_scrape", {"urls": list(URLS)})
    assert not call.is_error
    text = "\n".join(part.text for part in call.content if part.type == "text")
    first, missing, last = [text.index(url) for url in URLS]
    assert "Reading 0." in text[first:missing] and "Reading 2." in text[last:]
    assert "not received" in text[missing:last] and "2 of 3" in text[missing:last]
