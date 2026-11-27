"""Each read keeps which step took the time (docs/DESIGN.md section 5, Failing fast, Steps)."""

import asyncio
import json
import time
from datetime import UTC, datetime

from hearth import read_steps
from hearth.config import Settings
from hearth.daemon.reads import _document_fields, batch_fields
from hearth.engine.router import Engine, ScrapeResult
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output import render_document
from tests.support.engine_defaults import NullCache, SchemeGate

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
        read_steps.time_line(meta) == "Time: render 3.1 s, recovery 8.0 s, owner's browser 12.4 s"
    )
    assert read_steps.time_line({}) is None
    assert read_steps.time_line({read_steps.META: "not json"}) is None


class Timed(Engine):
    """A refused render, then a copy lookup that finds nothing; each takes a moment."""

    async def _browser_scrape(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.2)
        return ScrapeResult(wall(url))

    async def _recover(self, url, options, deadline, failed):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.3)
        return failed


async def test_a_read_carries_its_steps_and_a_slow_failure_states_them() -> None:
    settings = Settings(http_first={"enabled": False}, browser_recovery={"enabled": False})
    async with Timed(settings, cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(fresh=True))
    steps = read_steps.decoded(doc.meta)
    assert set(steps) == {"render", "copy"}
    assert 0.1 <= steps["render"] <= 0.5 and 0.2 <= steps["copy"] <= 0.6
    # Under 10 s the reply stays as it was; from 10 s it names the steps.
    assert "Time:" not in render_document(doc)
    slow = doc.model_copy(update={"diagnostics": Diagnostics(total_ms=12_000)})
    assert "Time: render 0.2 s, copy 0.3 s" in render_document(slow)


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
