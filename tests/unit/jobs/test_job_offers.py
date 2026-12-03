"""The job kind through the real `offers` front door, and the paging decisions, over fakes."""

import asyncio
import json
import threading
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies
from tests.unit.jobs.fixtures import STAMP, TODAY, mosaic, query, snapshot

from hearth.daemon import offer_jobs
from hearth.engine.snapshot.model import PageSnapshot
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.jobs import service
from hearth.offers.jobs.pages import Found
from hearth.offers.jobs.service import research
from hearth.offers.jobs.sites import boards

_HOSTS = {
    "boards-api.greenhouse.io",
    "api.ashbyhq.com",
    "api.lever.co",
    "www.indeed.com",
    "www.simplyhired.com",
    "builtin.com",
}


def _json(url: str, data: object) -> Document:
    body = json.dumps(data)
    return Document(
        url=url, final_url=url, status="ok", markdown=body, content_type="json", fetched_at=STAMP
    )


def _missing(url: str) -> Document:
    return Document(url=url, final_url=url, status="not_found", http_status=404, fetched_at=STAMP)


def _greenhouse_job(ident: int, title: str) -> dict[str, object]:
    return {
        "id": ident,
        "title": title,
        "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{ident}",
        "location": {"name": "San Francisco, CA"},
        "first_published": "2026-11-20T10:00:00-05:00",
        "company_name": "Acme",
    }


async def _fake_read(
    engine: object, pool: object, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    assert urlsplit(target.url).hostname in _HOSTS, target.url
    if target.source == "greenhouse":
        assert target.url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
        jobs = [
            _greenhouse_job(1, "Lead Software Engineer, Payments"),
            _greenhouse_job(2, "Recruiting Coordinator"),
        ]
        return _json(target.url, {"jobs": jobs, "meta": {"total": 2}}), None
    return _missing(target.url), None


async def test_job_goes_through_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    monkeypatch.setattr(offer_jobs, "read_page", _fake_read)
    arguments = {
        "kind": "job",
        "query": "software engineer",
        "employer": "Acme",
        "destination": "San Francisco, CA",
        "features": ["lead"],
    }
    reply = await server.call_tool("offers", arguments)
    text = reply.content[0].text
    assert text.startswith(
        "software engineer · at Acme · within 25 mi of San Francisco, CA · lead: 2 postings"
    )
    assert "1. Lead Software Engineer, Payments · Acme · San Francisco, CA · pay not stated" in text
    assert "Greenhouse board 2 of 2 read, 1 matched" in text
    assert "Nothing from · Indeed (not found (http 404))" in text
    with pytest.raises(ToolError, match="job needs query"):
        await server.call_tool("offers", {"kind": "job", "destination": "remote"})
    with pytest.raises(ToolError, match="does not take model"):
        await server.call_tool("offers", {"kind": "job", "query": "x", "model": "y"})
    with pytest.raises(ToolError, match="sort by newest or pay"):
        await server.call_tool("offers", {"kind": "job", "query": "x", "sort": "price"})


def _lever_item(n: int) -> dict[str, object]:
    return {
        "id": f"id{n}",
        "text": f"Software Engineer {n}",
        "hostedUrl": f"https://jobs.lever.co/acme/id{n}",
        "categories": {"location": "Austin, TX"},
    }


def _indeed_page(url: str) -> tuple[Document, PageSnapshot]:
    card = {
        "jobkey": "k1",
        "displayTitle": "Software Engineer 0",
        "company": "Acme",
        "formattedLocation": "Austin, TX",
    }
    stale = {**card, "jobkey": "k2", "displayTitle": "Software Engineer 9"}
    doc = Document(url=url, final_url=url, status="ok", markdown="cards", fetched_at=STAMP)
    return doc, snapshot(url, mosaic(card, stale))


async def test_boards_read_every_page_and_job_sites_only_while_matches_are_short(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(boards, "LEVER_PAGE", 2)
    asked: list[str] = []

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        asked.append(target.url)
        if target.source == "lever":
            first = "skip=" not in target.url
            items = [_lever_item(0), _lever_item(1)] if first else [_lever_item(2)]
            return _json(target.url, items), None
        if target.source == "indeed":
            return _indeed_page(target.url)
        return _missing(target.url), None

    q = query("software engineer", "Austin, TX", employer="Acme", limit=1)
    report = await research(q, read, today=TODAY)
    lever = [u for u in asked if "lever" in u]
    assert lever[-1].endswith("&skip=2") and len(lever) == 2
    assert not any("start=10" in u for u in asked)  # enough matches: no second Indeed page
    line = next(s for s in report.sources if s.source == "lever")
    assert (line.read, line.pages) == (3, 2)
    # The board was read in full: Indeed's posting it does not hold is not open there.
    assert dict(report.left_out)["not on the employer's board"] == 1
    assert report.matched == 3


async def test_early_pricing_sees_the_board_while_another_source_finishes() -> None:
    loop = asyncio.get_running_loop()
    owner = threading.current_thread()
    arrived = threading.Event()

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        return _missing(target.url), None

    q = query("engineer")
    run = service._Run(q, read, TODAY)

    def add_site() -> None:
        run.found["indeed"] = [Found(())]
        arrived.set()

    class BoardPages(list[Found]):
        def __iter__(self) -> Iterator[Found]:
            # Finish the site on the event loop while the board is being enumerated.
            loop.call_soon_threadsafe(add_site)
            if threading.current_thread() is not owner:
                assert arrived.wait(timeout=5)
            return super().__iter__()

    run.found["greenhouse"] = BoardPages([Found(())])
    _, early = service._pricing(run, q)
    await early()
    assert await asyncio.to_thread(arrived.wait, 5)


@pytest.mark.parametrize("cancel_call", [True, False], ids=["cancel", "source-fails"])
async def test_job_call_joins_early_pricing_and_other_source_reads(cancel_call: bool) -> None:
    pricing_started = asyncio.Event()
    active: set[str] = set()
    release = asyncio.Event()

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        if target.source == "greenhouse":
            board = {"jobs": [_greenhouse_job(17, "Software Engineer")]}
            return _json(target.url, board), None
        if target.source == "indeed" and not cancel_call:
            await pricing_started.wait()
            raise ValueError("inventory failed")
        active.add(target.source)
        try:
            if target.role == "detail":
                pricing_started.set()
            await release.wait()
        finally:
            active.remove(target.source)
        return _missing(target.url), None

    task = asyncio.create_task(research(query("software engineer", employer="Acme"), read))
    try:
        await asyncio.wait_for(pricing_started.wait(), timeout=5)
        if cancel_call:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ValueError, match="inventory failed"):
                await task
        assert not active, f"reads still active after research exited: {sorted(active)}"
    finally:
        release.set()


async def test_failed_next_page_joins_other_next_page_reads() -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()
    release = asyncio.Event()

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        if target.source == "indeed":
            await started.wait()
            raise ValueError("next page failed")
        started.set()
        try:
            await release.wait()
        finally:
            stopped.set()
        return _missing(target.url), None

    run = service._Run(query(), read, TODAY)
    for key in ("indeed", "builtin"):
        run.found[key] = [Found((), next_url=f"https://example.com/{key}/2")]
    try:
        with pytest.raises(ValueError, match="next page failed"):
            await run.more(matched=0)
        assert stopped.is_set(), "sibling next-page read is still running"
    finally:
        release.set()
