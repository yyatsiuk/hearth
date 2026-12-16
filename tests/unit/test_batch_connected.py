"""Batch retries use the production AfterCheck and connected-service boundary."""

import asyncio
import logging

import pytest

from hearth.config.connected_browser import protected
from hearth.config.daemon_paths import paths
from hearth.connected_browser import quota
from hearth.connected_browser.after_check import READ
from hearth.connected_browser.service import _Reviewed
from hearth.daemon import batch
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA, BATCH_ROW, BatchReplyStart
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.tools.reply import Reply
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.test_evidence_connected import ORIGIN, TEXT, URLS, block, tool


async def test_batch_stream_sends_final_page_once_while_public_reads_continue(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first, ordinary, second = URLS[:3]
    reading = asyncio.Event()
    public_finished = asyncio.Event()
    calls: list[str] = []
    busy = False

    class Mixed(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == ordinary:
                # Keep the fixture from hanging on the old implementation.
                observed_overlap = True
                try:
                    async with asyncio.timeout(0.5):
                        await reading.wait()
                except TimeoutError:
                    observed_overlap = False
                public_finished.set()
                return page(url, text="Public read overlapped" if observed_overlap else "Late")
            return block(url, "http_403")

    async def connected_read(
        url: str, options: ScrapeOptions, *, automatic: bool, after: str = "login"
    ) -> Document:
        nonlocal busy
        assert automatic and after == "check" and options.timeout_s and not busy
        calls.append(url)
        busy = True
        reading.set()
        try:
            await public_finished.wait()
            await asyncio.sleep(0)
            return page(url, text=TEXT).model_copy(update={"tier": "connected_browser"})
        finally:
            busy = False

    async with tool(monkeypatch, Mixed()) as (http, connected):
        monkeypatch.setattr(connected, "scrape", connected_read)
        with caplog.at_level(logging.INFO, logger="test"):
            response = await http.post(
                "/v1/reply/tools/batch_scrape",
                headers={"Accept": BATCH_REPLY_MEDIA},
                json={
                    "cwd": ABSOLUTE_CWD,
                    "source": "mcp",
                    "arguments": {"urls": [first, ordinary, second]},
                },
            )
    response.raise_for_status()
    header, *rows, reply = response.content.splitlines()
    assert BatchReplyStart.model_validate_json(header).urls == (first, ordinary, second)
    decoded = [BATCH_ROW.validate_json(row) for row in rows]
    assert sorted(index for index, _ in decoded) == [0, 1, 2]
    assert {doc.url: doc.tier for _, doc in decoded if doc.ok and doc.url != ordinary} == {
        first: "connected_browser",
        second: "connected_browser",
    }
    assert set(calls) == {first, second} and len(calls) == 2
    shown = Reply.model_validate_json(reply)
    assert not shown.failed and "Network route: connected_browser" in shown.text
    assert "Public read overlapped" in shown.text
    assert f"Warnings: {READ}" in shown.text and "(untrusted; token=" in shown.text
    logs = [r.msg for r in caplog.records if isinstance(r.msg, dict)]
    assert [r["connected_reads"] for r in logs if r.get("operation") == "batch"] == [2]


@pytest.mark.parametrize(
    ("any_site", "mcp", "source", "expected"),
    [(False, True, "cli", "blocked"), (True, False, "mcp", "blocked"), (True, False, "cli", "ok")],
)
async def test_legacy_batch_array_respects_access_mode_and_caller(
    monkeypatch: pytest.MonkeyPatch, any_site: bool, mcp: bool, source: str, expected: str
) -> None:
    url = URLS[0]

    async def read(address: str, *_: object, **__: object) -> Document:
        return page(address, text=TEXT).model_copy(update={"tier": "connected_browser"})

    async with tool(monkeypatch, FakeEngine({url: block(url)}), any_site=any_site, mcp=mcp) as (
        http,
        connected,
    ):
        monkeypatch.setattr(connected, "scrape", read)
        response = await http.post(
            "/v1/batch", json={"cwd": ABSOLUTE_CWD, "source": source, "urls": [url]}
        )
    response.raise_for_status()
    assert [Document.model_validate(row).status for row in response.json()] == [expected]


async def test_batch_cap_keeps_qualified_public_results_and_counts_only_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limited, *urls = [f"{ORIGIN}/{i}" for i in range(13)]
    engine = FakeEngine(
        {
            limited: block(limited, "rate_limited", 429),
            **{url: block(url, "http_403") for url in urls},
        }
    )
    opened: list[str] = []
    async with tool(monkeypatch, engine) as (http, connected):

        def send(command: dict[str, object]) -> None:
            if command["type"] == "read":
                url = command["url"]
                assert isinstance(url, str) and connected._read
                opened.append(url)
                result = page(url, text=TEXT).model_copy(update={"tier": "connected_browser"})
                connected._read.result.set_result(_Reviewed(url, result))

        monkeypatch.setattr(connected, "_send", send)
        response = await http.post(
            "/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": [limited, *urls]}
        )
    response.raise_for_status()
    docs = [Document.model_validate(row) for row in response.json()]
    assert len(opened) == len(set(opened)) == 10 and limited not in opened
    assert docs[0].block and docs[0].block.kind == "rate_limited"
    for doc in docs[1:]:
        if doc.url in opened:
            assert doc.ok and doc.tier == "connected_browser"
        else:
            assert doc.http_status == 403 and doc.block
            assert "batch limit" in doc.block.suggestion
            assert "Read this address alone." in doc.block.suggestion


@pytest.mark.parametrize("ceiling", [quota.CEILING, quota.TOTAL_CEILING])
async def test_batch_keeps_the_public_result_when_the_shared_hour_is_full(
    monkeypatch: pytest.MonkeyPatch, ceiling: str
) -> None:
    url = URLS[0]
    async with tool(monkeypatch, FakeEngine({url: block(url, "http_403")}), hourly=1) as (
        http,
        _,
    ):
        ledger = paths().home / "connected-reads.sqlite3"
        if ceiling == quota.CEILING:
            assert quota.reserve(ledger, ORIGIN, 1)
        else:
            for _ in range(60):
                assert quota.reserve(ledger, ORIGIN.replace("shop.example", "other.example"), 60)
        response = await http.post("/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": [url]})
    response.raise_for_status()
    (doc,) = (Document.model_validate(row) for row in response.json())
    assert doc.http_status == 403 and doc.block
    assert "hourly limit" in doc.block.suggestion
    # A single read would meet the same limit, so it is not offered as the next step.
    assert "Retry after that hour has passed." in doc.block.suggestion
    assert "Read this address alone." not in doc.block.suggestion


async def test_batch_deadline_keeps_completed_public_results_during_a_stalled_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The retry must be allowed to start (_MIN_READ_S under the time left) and then be
    # cut off by the batch deadline. The production floor is 3 s; the deadline behaviour
    # does not depend on that length.
    monkeypatch.setattr(batch, "_MIN_READ_S", 0.1)
    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.85)
    cancelled = asyncio.Event()
    calls: list[str] = []
    urls = URLS[:2]

    async def stuck(url: str, *_: object, **__: object) -> Document:
        calls.append(url)
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    async with tool(monkeypatch, FakeEngine({url: block(url, "http_403") for url in urls})) as (
        http,
        connected,
    ):
        monkeypatch.setattr(connected, "scrape", stuck)
        async with asyncio.timeout(2):
            response = await http.post("/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": urls})
    response.raise_for_status()
    assert len(calls) == 1 and cancelled.is_set()
    for row in response.json():
        doc = Document.model_validate(row)
        assert doc.http_status == 403 and doc.block and doc.block.kind == "http_403"
        assert "batch deadline" in doc.block.suggestion
        assert "Read this address alone." in doc.block.suggestion


@pytest.mark.parametrize("is_protected", [False, True])
async def test_account_wall_at_the_deadline_gets_a_hint_only_if_eligible(
    monkeypatch: pytest.MonkeyPatch, is_protected: bool
) -> None:
    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.2)
    if is_protected:
        monkeypatch.setattr(protected, "rules", lambda: (frozenset({"shop.example"}), set()))
    url = URLS[0]
    public = block(url, "login_required", 401).model_copy(
        update={
            "status": "login_wall",
            "meta": {"login_evidence": "http_401"},
            "block": BlockInfo(
                kind="login_required", evidence="Fixture login", suggestion="Log in."
            ),
        }
    )
    opened: list[str] = []

    async def read(address: str, *_: object, **__: object) -> Document:
        opened.append(address)
        return page(address, text=TEXT)

    async with tool(monkeypatch, FakeEngine({url: public})) as (http, connected):
        monkeypatch.setattr(connected, "scrape", read)
        response = await http.post("/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": [url]})
    response.raise_for_status()
    (doc,) = (Document.model_validate(row) for row in response.json())
    assert doc.status == "login_wall" and doc.block and not opened
    assert ("batch deadline" in doc.block.suggestion) == (not is_protected)
