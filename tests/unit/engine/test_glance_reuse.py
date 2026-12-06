"""A later scrape reuses what a glance read whole; a glance that may hold less is never served.

A glance is a deep search's read or an evidence call's read (docs/DESIGN.md section 5).
The scrape can use browser recovery, so its cache key can differ from the glance's.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.ladder import public as public_module
from hearth.models import DocStats, Document, ScrapeOptions
from hearth.request_context import glance, live_only
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import HOST, Site, trust
from tests.unit.engine.test_http_first_stand_in import Slot, evidence_page

SETTINGS = Settings(http_first={"enabled": True})
LATER = ScrapeOptions(fallback=False)  # a scrape as the CLI sends it with --no-fallback


async def evidence_read(engine: Engine, url: str, seconds: float = 5) -> Document:
    slot = Slot(asyncio.get_running_loop().time() + seconds)
    with evidence_page(slot):
        return await engine.scrape(url, ScrapeOptions(timeout_s=seconds, fallback=False))


async def deep_read(engine: Engine, url: str, seconds: float = 5) -> Document:
    with live_only(), glance():
        return await engine.scrape(url, ScrapeOptions(timeout_s=seconds, fallback=False))


async def test_a_trusted_hosts_plain_reading_from_an_evidence_call_serves_the_next_scrape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        first = await evidence_read(engine, HOST + "/doc")
        later = await engine.scrape(HOST + "/doc", LATER)
    assert first.meta["html_source"] == "http_first" and not first.cached
    assert later.cached and later.meta["html_source"] == "http_first"
    assert later.markdown == first.markdown
    assert site.requests == [HOST + "/doc"] and site.renders == []


async def test_a_data_file_a_deep_search_read_serves_the_next_scrape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, json={"rate": 4.25, "unit": "%"}))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        first = await deep_read(engine, HOST + "/rates.json")
        later = await engine.scrape(HOST + "/rates.json", LATER)
    assert first.ok and first.content_type == "json" and not first.cached
    assert later.cached and later.markdown == first.markdown
    assert site.requests == [HOST + "/rates.json"]


async def test_a_glance_that_may_hold_less_is_never_served_as_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        # A deep search's render: no scroll pass, waits cut to 2 s.
        glanced = await deep_read(engine, HOST + "/deep")
        after_glance = await engine.scrape(HOST + "/deep", LATER)
        # An evidence call's plain reading standing in for a render that was not back.
        site.hold = asyncio.Event()
        slot = Slot(asyncio.get_running_loop().time() + 5)
        asyncio.get_running_loop().call_later(0.2, slot.call_needs_it.set)
        with evidence_page(slot):
            stood_in = await engine.scrape(HOST + "/standin", ScrapeOptions(timeout_s=5))
        site.hold = None
        after_stand_in = await engine.scrape(HOST + "/standin", LATER)
        await engine.http_first.drain()
    assert glanced.tier == "browser" and stood_in.meta["html_source"] == "http_stand_in"
    assert not after_glance.cached and not after_stand_in.cached
    # Each page was read again in the browser.
    assert site.renders == [HOST + "/deep", HOST + "/deep", HOST + "/standin", HOST + "/standin"]


class _Record:
    """A site API's answer, as an adapter capture returns it."""

    def __init__(self, url: str) -> None:
        self.url = url

    async def read(self, ctx: FetchContext, options: ScrapeOptions) -> tuple[Document, Any]:
        document = Document(
            url=self.url,
            final_url=self.url,
            status="ok",
            tier="adapter",
            content_type="adapter",
            markdown="# relay-kit 2.4.0\n\nWeekly downloads: 1,204.",
            stats=DocStats(words=6),
            fetched_at=datetime.now(UTC),
        )
        return document, self


@pytest.mark.parametrize(
    ("companion_s", "reused"), [(0.0, True), pytest.param(1.5, False, marks=pytest.mark.slow)]
)
async def test_a_site_api_read_is_reused_unless_the_glances_deadline_cut_its_extra_request(
    monkeypatch: pytest.MonkeyPatch, companion_s: float, reused: bool
) -> None:
    asked: list[str] = []

    async def adapter(ctx: FetchContext, options: ScrapeOptions) -> _Record:
        asked.append(ctx.url)
        try:
            # An optional second request, as the registry adapters make for download counts.
            async with ctx.companion_budget(4.0, reserve_s=0.25):
                await asyncio.sleep(companion_s)
        except TimeoutError:
            pass  # the record is read without it
        return _Record(ctx.url)

    monkeypatch.setattr(public_module, "fetch_adapter", adapter)
    url = "https://registry.example-forum.com/relay-kit"
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        # A 2 s glance leaves the adapter about 1.2 s, so a 1.5 s extra request is cut.
        # Sleeping the companion's own 4 s budget only waits longer for the same cut.
        await deep_read(engine, url, seconds=2)
        later = await engine.scrape(url, LATER)
    assert later.cached is reused
    assert asked == ([url] if reused else [url, url])
