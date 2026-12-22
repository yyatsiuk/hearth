"""A long PDF is parsed as far as its caller needs, and a query that runs out of time answers
from the pages read. A fake clock charges each page, so no test depends on the machine."""

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from mcp.types import CallToolResult

from hearth.config import PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon import client
from hearth.engine.direct import resources
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf import reader as pdf_module
from hearth.engine.pdf.source import PdfSource
from hearth.engine.router import Engine
from hearth.mcp import server as mcp_server
from hearth.output.render import render_document
from hearth.tools.requests import Health
from tests.support.engine_defaults import SchemeGate
from tests.support.pdf_builder import PdfBuilder
from tests.support.scanned_pdf import scanned

_URL = "http://127.0.0.1:8000/ledger.pdf"
_LINE = "The harbour ledger lists each vessel, its berth, tonnage and cargo for the season."


def book(pages: int, lines: int = 7) -> bytes:
    pdf = PdfBuilder()
    for number in range(1, pages + 1):
        pdf.page().text(56, 60, f"Chapter {number}. Accounts", size=18, font="hebo")
        for row in range(lines):
            pdf.text(56, 100 + row * 13, f"{_LINE} Entry {number}-{row}.", size=9)
    return pdf.build()


def resource(body: bytes) -> RawResource:
    headers = {"content-type": "application/pdf"}
    return RawResource(_URL, _URL, 200, headers, body, datetime.now(UTC))


@dataclass
class Clock:
    """Stands in for the parser's clock and charges a fixed time for every page parsed."""

    page_s: float = 1.0
    now: float = 0.0
    parsed: list[int] = field(default_factory=list)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    real_page = PdfSource.page

    def page(source: PdfSource, number: int) -> Any:
        fake.now += fake.page_s
        fake.parsed.append(number)
        return real_page(source, number)

    monkeypatch.setattr(PdfSource, "page", page)
    monkeypatch.setattr(
        pdf_module, "time", SimpleNamespace(monotonic=lambda: fake.now, time=time.time)
    )
    return fake


@dataclass
class Site:
    clock: Clock
    pdf: bytes
    downloads: list[str] = field(default_factory=list)


@pytest.fixture
async def site(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[Site]:
    """The real daemon's tools over a 20-page PDF, with the parser run in this process."""
    served = Site(clock, book(20))
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))

    def download(request: httpx.Request) -> httpx.Response:
        served.downloads.append(str(request.url))
        return httpx.Response(200, content=served.pdf, headers={"Content-Type": "application/pdf"})

    def parse(
        raw: RawResource,
        *,
        deadline: float | None = None,
        first_page: int = 1,
        searching: bool = False,
        **bounds: Any,
    ) -> Any:
        return pdf_module._parse_pdf(raw, first_page, 600, searching=searching, **bounds)

    monkeypatch.setattr(resources, "read_pdf", parse)
    monkeypatch.setattr(pdf_module, "read_pdf", parse)
    gate = SchemeGate()
    engine = Engine(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(download))
    )
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: engine)
    app = daemon.create_app(settings, lambda: None)

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    def connect(self: client.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        )

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(client.ServiceClient, "__init__", connect)
    monkeypatch.chdir(tmp_path)
    async with app.router.lifespan_context(app):
        yield served


async def call(tool: str, **arguments: Any) -> str:
    result = await mcp_server.server.call_tool(tool, arguments)
    assert isinstance(result, CallToolResult)
    return "\n".join(item.text for item in result.content if item.type == "text")


def test_a_query_read_leaves_time_to_rank_the_text_it_hands_over(clock: Clock) -> None:
    """Ranking took about 1 s per million characters, after the parser had stopped."""
    clock.page_s = 0.02
    budget = 1.31

    doc = pdf_module._parse_pdf(resource(book(40, lines=60)), budget_s=budget, searching=True)

    assert "pdf_time_limit" in doc.diagnostics.warnings
    assert budget - clock.now >= 0.5 + 1e-6 * len(doc.markdown)
    reply = render_document(doc, query="harbour ledger berth")
    assert f"only pages 1-{doc.meta['pdf_last_page']} of 40 were searched" in reply
    assert f"first_page={int(doc.meta['pdf_last_page']) + 1}" in reply


async def test_a_read_stops_once_its_reply_is_full(site: Site) -> None:
    reply = await call("scrape", url=_URL, max_chars=1500)

    last = len(site.clock.parsed)
    assert 3 < last < 10
    assert f"only pages 1-{last} of 20 were read; reading stopped once the reply was full." in reply
    assert "pdf_reply_full" in reply and "time limit" not in reply
    assert f'"first_page": {last + 1}' in reply
    # A total the reading does not know is not printed as if it were the document's.
    assert f"characters read from pages 1-{last}" in reply
    assert " words read · " in reply


async def test_a_follow_up_the_held_pages_cover_is_not_parsed_again(site: Site) -> None:
    await call("scrape", url=_URL, max_chars=1500)
    parsed = len(site.clock.parsed)

    again = await call("scrape", url=_URL, max_chars=1500)
    onward = await call("scrape", url=_URL, max_chars=1500, offset=1500)

    assert len(site.clock.parsed) == parsed and len(site.downloads) == 1
    assert "reading stopped once the reply was full" in again
    assert "Characters 1,501-" in onward


@pytest.mark.parametrize(
    ("tool", "arguments", "found"),
    [
        ("scrape", {"max_chars": 100_000}, "Entry 20-6."),
        ("scrape", {"max_chars": 1500, "offset": 9000}, "Entry 14-6."),
        ("scrape", {"section": "Chapter 18. Accounts"}, "Entry 18-6."),
        ("scrape", {"query": "Entry 19-3"}, "Entry 19-3."),
        ("outline", {}, "Chapter 20. Accounts"),
    ],
)
async def test_a_read_that_needs_more_gets_it_from_the_held_download(
    site: Site, tool: str, arguments: dict[str, Any], found: str
) -> None:
    await call("scrape", url=_URL, max_chars=1500)
    held = len(site.clock.parsed)

    reply = await call(tool, url=_URL, **arguments)
    parsed = len(site.clock.parsed)
    repeated = await call(tool, url=_URL, **arguments)

    assert found in reply and found in repeated
    assert f"only pages 1-{held} of 20" not in reply
    # A later offset is another bounded reply; every other read here takes the whole PDF.
    assert ("reply was full" in reply) == ("offset" in arguments)
    assert len(site.downloads) == 1
    assert len(site.clock.parsed) == parsed  # the longer reading is held in its turn


def _markdown_under(folder: Path) -> str:
    return "".join(path.read_text(encoding="utf-8") for path in folder.rglob("*.md"))


@pytest.mark.parametrize(
    "arguments", [{"url": _URL, "path": "l.md"}, {"urls": [_URL], "path": "l"}]
)
async def test_save_writes_the_whole_pdf_after_a_bounded_read(
    site: Site, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    await call("scrape", url=_URL, max_chars=1500)

    await call("save", **arguments)

    assert "Entry 20-6." in _markdown_under(tmp_path)
    if "url" in arguments:  # a batch reads under its own cache key and downloads again
        assert len(site.downloads) == 1


def test_a_pdf_parsed_within_that_time_is_the_same_reading(clock: Clock) -> None:
    raw = resource(book(3))

    bounded = pdf_module._parse_pdf(raw, budget_s=600, shown=100)

    assert clock.parsed == [0, 1, 2]
    assert bounded == pdf_module._parse_pdf(raw, budget_s=600)


def test_a_slow_page_after_the_reply_is_full_is_not_a_time_limit(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    def stalls(raster: object, timeout_s: float) -> None:
        waits.append(timeout_s)
        clock.now += timeout_s

    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "recognise", stalls)

    doc = pdf_module._parse_pdf(resource(scanned(book(3), pages={1})), budget_s=600, shown=100)

    assert waits and waits[0] <= 6
    assert doc.meta["pdf_last_page"] == "1" and doc.meta["pdf_pages"] == "3"
    assert "pdf_reply_full" in doc.diagnostics.warnings
    assert "pdf_time_limit" not in doc.diagnostics.warnings


@pytest.mark.slow
def test_the_parser_process_is_told_how_much_the_reply_shows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[object] = []
    spawn = pdf_module.spawn

    def spy(*args: Any, **kwargs: Any) -> Any:
        told.append(kwargs.get("shown"))
        return spawn(*args, **kwargs)

    monkeypatch.setattr(pdf_module, "spawn", spy)

    doc = pdf_module.read_pdf(resource(book(3)), shown=100)

    assert told == [100]
    assert doc.status == "ok" and "Entry 3-6." in doc.markdown
