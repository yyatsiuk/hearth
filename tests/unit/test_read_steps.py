"""Each read keeps which step took the time (docs/DESIGN.md section 5, Failing fast, Steps)."""

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config import Settings
from hearth.daemon import scrape_call as reads
from hearth.daemon.scrape_call import _document_fields, batch_fields
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.reading import steps as read_steps
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import SLOW_MACHINE
from tests.unit.test_batch_output_files import service_client

URL = "https://tickets.example-forum.com/series/1"


def wall(url: str = URL, total_ms: int = 0, meta: dict[str, str] | None = None) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="blocked",
        http_status=403,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="challenge", suggestion="x"),
        diagnostics=Diagnostics(total_ms=total_ms),
        meta=meta or {},
    )


def test_settling_counts_inside_the_render_and_a_render_inside_a_copy_does_not() -> None:
    with read_steps.read_steps() as steps:
        with read_steps.step("render"), read_steps.step("settling"):
            time.sleep(0.06)
        # The copy route reads its copy through the ladder: that is the copy's time.
        with read_steps.step("copy"), read_steps.step("render"), read_steps.step("settling"):
            time.sleep(0.06)
        with read_steps.step("settling"):  # settling outside a render is not a step
            pass
    assert set(steps) == {"render", "settling", "copy"}
    stored = json.loads(read_steps.encoded({"render": 3.4, "settling": 1.2, "copy": 2.0}, 0.6))
    # The render is told without its settling; the names keep the ladder's order.
    assert stored == {"render": 2.2, "settling": 1.2, "copy": 2.0, "pacing": 0.6}
    assert list(stored) == ["render", "settling", "copy", "pacing"]


def test_the_time_line_names_each_step() -> None:
    meta = {read_steps.META: read_steps.encoded({"render": 3.1, "recovery": 8.0, "owner": 12.4}, 0)}
    assert (
        read_steps.time_line(meta, 24_000)
        == "Time: 24.0 s total, render 3.1 s, recovery 8.0 s, owner's browser 12.4 s"
    )
    assert read_steps.time_line({}, 12_000) == "Time: 12.0 s total"
    assert read_steps.time_line({read_steps.META: "not json"}, 12_000) == "Time: 12.0 s total"


async def test_abandoned_render_counts_its_steps_up_to_the_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1.0
    monkeypatch.setattr(read_steps, "time", SimpleNamespace(monotonic=lambda: now))
    settling, release = asyncio.Event(), asyncio.Event()

    async def browser() -> None:
        nonlocal now
        with read_steps.step("render"):
            now = 3.0
            with read_steps.step("settling"):
                settling.set()
                await release.wait()

    with read_steps.read_steps() as steps:
        task = asyncio.create_task(browser())
        await settling.wait()
        now = 8.0
        read_steps.stop_task_steps(task)
        at_reply = read_steps.encoded(steps)
        now = 40.0
        release.set()
        await task
    assert json.loads(at_reply) == {"render": 2.0, "settling": 5.0}
    assert read_steps.encoded(steps) == at_reply


def test_short_read_and_commit_appear_in_json_at_millisecond_precision() -> None:
    meta = {
        read_steps.META: read_steps.encoded(
            {"direct": 0.0234, "cache_write": 0.0013, "copy": 0.00001}
        )
    }
    assert read_steps.decoded(meta) == {"direct": 0.023, "cache_write": 0.001}
    assert read_steps.time_line(meta, 25) == "Time: 0.0 s total"


class Timed(Engine):
    """A refused render, then a copy lookup that finds nothing; each takes a moment."""

    async def render(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.2)
        return ScrapeResult(wall(url))

    async def read_copy(self, url, options, deadline, failed):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.3)
        return failed


@pytest.mark.slow
async def test_a_read_carries_its_steps_and_a_slow_failure_states_them() -> None:
    settings = Settings(http_first={"enabled": False}, browser_recovery={"enabled": False})
    async with Timed(settings, cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        engine.page_recovery.copies.read = engine.read_copy  # type: ignore[method-assign]
        engine.browser_reader.read = engine.render  # type: ignore[method-assign]
        doc = await engine.scrape(URL, ScrapeOptions(fresh=True))
    steps = read_steps.decoded(doc.meta)
    assert steps.keys() >= {"render", "copy"}
    assert 0.1 <= steps["render"] <= 0.5 * SLOW_MACHINE
    assert 0.2 <= steps["copy"] <= 0.6 * SLOW_MACHINE
    # Under 10 s the reply stays as it was; from 10 s it names the steps.
    assert "Time:" not in render_document(doc)
    slow = doc.model_copy(update={"diagnostics": Diagnostics(total_ms=12_000)})
    assert "Time: 12.0 s total" in render_document(slow)
    named = f"render {steps['render']:.1f} s, copy {steps['copy']:.1f} s"
    assert named in render_document(slow)


async def test_cache_commit_and_reuse_time_this_read(monkeypatch: pytest.MonkeyPatch) -> None:
    page = Document(
        url=URL,
        final_url=URL,
        status="ok",
        fetched_at=datetime.now(UTC),
        markdown="A ferry timetable.",
        diagnostics=Diagnostics(navigation_ms=15, warnings=("thin_content",)),
    )

    class Cache(NullCache):
        stored: Document | None = None

        async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
            await asyncio.sleep(0.12)
            self.stored = document

        async def get(self, url: str, options: ScrapeOptions) -> Document | None:
            assert self.stored is not None
            await asyncio.sleep(0.02)
            return self.stored

    async def render(*args: object, **kwargs: object) -> ScrapeResult:
        return ScrapeResult(page)

    cache = Cache()
    monkeypatch.setattr(BrowserReader, "read", render)
    settings = Settings(http_first={"enabled": False})
    async with Engine(settings, cache=cache, gate=SchemeGate(), passes=None) as engine:
        fresh = await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert fresh.diagnostics.total_ms >= 115
        assert read_steps.decoded(fresh.meta)["cache_write"] >= 0.1
        assert fresh.diagnostics.navigation_ms == 15
        # A row from an earlier build can carry a slow render.
        assert cache.stored is not None
        assert read_steps.META not in cache.stored.meta
        cache.stored = cache.stored.model_copy(
            update={
                "diagnostics": page.diagnostics.model_copy(update={"total_ms": 27_000}),
            }
        )
        start = time.monotonic()
        cached = await engine.scrape(URL)
        wall_ms = (time.monotonic() - start) * 1000
    assert cached.cached and cached.markdown == page.markdown
    assert cached.diagnostics.warnings == page.diagnostics.warnings
    assert cached.diagnostics.navigation_ms is None
    assert 15 <= cached.diagnostics.total_ms <= wall_ms
    stages = read_steps.decoded(cached.meta)
    assert stages["cache_read"] >= 0.015 and "cache_write" not in stages


def test_an_ok_read_states_its_steps_only_in_its_json() -> None:
    meta = {read_steps.META: read_steps.encoded({"render": 21.0}, 0)}
    doc = Document(
        url=URL,
        final_url=URL,
        status="ok",
        markdown="The evening ferry leaves at seven. " * 20,
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(total_ms=21_000),
        meta=meta,
    )
    assert "Time:" not in render_document(doc)
    assert json.loads(doc.model_dump_json())["meta"][read_steps.META] == '{"render":21.0}'


def test_the_log_line_carries_the_steps() -> None:
    doc = wall(meta={read_steps.META: '{"render":3.1,"owner":12.4}'})
    assert _document_fields(doc)["steps"] == {"render": 3.1, "owner": 12.4}
    assert "steps" not in _document_fields(wall())
    fields = batch_fields([doc, wall()])
    assert fields["page_steps"] == [{"render": 3.1, "owner": 12.4}, {}]


async def test_daemon_log_and_json_include_the_requested_file_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original_save = reads.save_section

    def slow_save(
        doc: Document,
        section: str | None,
        path: str | Path,
        roots: Sequence[Path],
        *,
        overwrite: bool,
    ) -> str | None:
        time.sleep(0.12)
        return original_save(doc, section, path, roots, overwrite=overwrite)

    monkeypatch.setattr(reads, "save_section", slow_save)
    engine = FakeEngine({URL: page(URL)})
    with caplog.at_level(logging.INFO, logger="test"):
        settings = Settings(policy_defaults={"allow_private_hosts": True})
        async with service_client(monkeypatch, tmp_path, engine, settings) as client:
            response = await client.post(
                "/v1/scrape",
                json={
                    "cwd": str(tmp_path),
                    "url": URL,
                    "save_to": "result.md",
                    "browser": "public",
                },
            )
    assert response.status_code == 200
    document = Document.model_validate(response.json())
    assert document.ok and (tmp_path / "result.md").is_file()
    assert read_steps.decoded(document.meta)["save"] >= 0.1
    event = next(
        record.msg
        for record in caplog.records
        if isinstance(record.msg, dict) and record.msg.get("operation") == "scrape"
    )
    assert event["milliseconds"] >= event["read_ms"] == document.diagnostics.total_ms >= 115
