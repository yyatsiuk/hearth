"""The daemon records the outcome and arrival-time concurrency of each read."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon.batch_protocol import BATCH_MEDIA
from hearth.daemon.logging import JsonFormatter
from hearth.daemon.scrape_call import Reads, batch_fields
from hearth.models import BlockInfo, Document
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import FakeEngine, page

URL = "http://127.0.0.1/fixture"
LOGGER = "hearth.test.requests"


@pytest.fixture
async def http(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> AsyncIterator[httpx.AsyncClient]:
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(daemon, "configure_logging", lambda *args: logging.getLogger(LOGGER))
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: FakeEngine({URL: page(URL)}))
    app = daemon.create_app(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)), lambda: None
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://hearth"
        ) as client,
    ):
        yield client


def rows(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        json.loads(JsonFormatter().format(record))
        for record in caplog.records
        if record.name == LOGGER
    ]


def outcome(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row[key] for key in ("status", "http_status", "ended", "in_flight") if key in row}


async def test_refused_invalid_and_normal_read(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    body = {"url": URL, "cwd": str(tmp_path)}
    assert (
        await http.post("/v1/scrape", headers={"X-Hearth-Policy": "mismatch"}, json=body)
    ).status_code == 409
    assert (await http.post("/v1/scrape", json={})).status_code == 422
    normal = await http.post("/v1/scrape", json=body)
    assert normal.json()["status"] == "ok"
    refused, invalid, read = rows(caplog)
    assert outcome(refused) == {"status": "error", "http_status": 409, "in_flight": 1}
    assert outcome(invalid) == {"status": "error", "http_status": 422, "in_flight": 1}
    assert outcome(read) == {"status": "ok", "in_flight": 1}
    assert (read["operation"], read["tier"], read["host"]) == ("scrape", "browser", "127.0.0.1")


async def test_a_page_that_was_not_read_keeps_its_own_status(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    missing = "http://127.0.0.1/missing"
    reply = await http.post("/v1/scrape", json={"url": missing, "cwd": str(tmp_path)})
    assert (reply.status_code, reply.json()["status"]) == (200, "not_found")
    # The reply is a document, so the row says what the document says, not "ok".
    assert outcome(rows(caplog)[0]) == {"status": "not_found", "in_flight": 1}


async def test_handler_exception(
    http: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def fail(self: Reads, body: ScrapeRequest) -> Document:
        raise RuntimeError("private fixture detail")

    monkeypatch.setattr(Reads, "_scrape", fail)
    with pytest.raises(RuntimeError, match="private fixture detail"):
        await http.post("/v1/scrape", json={"url": URL, "cwd": str(tmp_path)})
    (row,) = rows(caplog)
    assert outcome(row) == {"status": "error", "ended": "RuntimeError", "in_flight": 1}
    assert "private fixture detail" not in json.dumps(row)


async def test_cancelled_overlapping_read(
    http: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    entered = asyncio.Event()

    async def pending(self: Reads, body: ScrapeRequest) -> Document:
        entered.set()
        await asyncio.Future()
        raise AssertionError("pending read must be cancelled")

    monkeypatch.setattr(Reads, "_scrape", pending)
    task = asyncio.create_task(http.post("/v1/scrape", json={"url": URL, "cwd": str(tmp_path)}))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            assert (await http.get("/v1/health")).status_code == 200
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finished, cancelled = rows(caplog)
    assert (finished["operation"], outcome(finished)) == (
        "health",
        {"status": "ok", "in_flight": 2},
    )
    assert (cancelled["operation"], outcome(cancelled)) == (
        "scrape",
        {"status": "error", "ended": "cancelled", "in_flight": 1},
    )


async def test_streamed_batch_logs_its_arrival(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    response = await http.post(
        "/v1/batch", headers={"Accept": BATCH_MEDIA}, json={"urls": [URL], "cwd": str(tmp_path)}
    )
    assert response.status_code == 200
    (row,) = rows(caplog)
    assert (row["operation"], outcome(row), row["pages_read"]) == (
        "batch",
        {"status": "ok", "in_flight": 1},
        1,
    )


def test_batch_kinds_count_only_unread_pages_in_order() -> None:
    read = page(URL)
    missing = read.model_copy(update={"status": "not_found"})

    def blocked(kind: str) -> Document:
        return read.model_copy(
            update={"status": "blocked", "block": BlockInfo(kind=kind, evidence="", suggestion="")}
        )

    fields = batch_fields([missing, blocked("timeout"), read, blocked("login"), blocked("timeout")])
    assert fields["pages_read"] == 1
    kinds = fields["page_kinds"]
    assert isinstance(kinds, dict)
    assert list(kinds.items()) == [("timeout", 2), ("login", 1), ("not_found", 1)]
    assert "page_kinds" not in batch_fields([read])
    assert "page_kinds" not in batch_fields([])


@pytest.mark.parametrize("path", ["/v1/private-lookup", "/v1/reply/tools/private-lookup"])
async def test_unknown_request_names_are_not_log_operations(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, path: str
) -> None:
    await http.post(path, json={})
    record = next(r for r in caplog.records if r.name == LOGGER)
    assert record.msg["operation"] == "unknown"


@pytest.mark.parametrize("operation", ["scrape", "map", "map/report", "crawl"])
async def test_invalid_authority_cannot_enter_request_host(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, tmp_path: Path, operation: str
) -> None:
    body = {"url": r"https://host.test\private\p/index", "cwd": str(tmp_path)}
    if operation == "crawl":
        body["out_dir"] = str(tmp_path / "out")
    await http.post("/v1/" + operation, json=body)
    record = next(r for r in caplog.records if r.name == LOGGER)
    assert record.msg["host"] == ""
