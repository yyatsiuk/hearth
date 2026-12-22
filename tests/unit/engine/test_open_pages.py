"""A page whose response forbids storing it stays open, in memory, for the client that read it.

The disk cache keeps none of it (test_no_store.py). Follow-up reads of the address are answered
from the reading still held, so the site is not asked again (docs/DESIGN.md section 5).
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Depends, FastAPI
from openpyxl import Workbook

from hearth.cache import inputs as cache_inputs
from hearth.cache.open_pages import OpenPages
from hearth.config import CacheSettings, RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.browser.passes import PassStore, StoredCookie
from hearth.engine.direct.client import DirectClient
from hearth.engine.extract.page_completeness import AWAITING_DATA
from hearth.engine.result import ScrapeResult
from hearth.models import Diagnostics, Document, ScrapeOptions
from hearth.output.document import render_document
from hearth.raw_resource import RawResource
from hearth.reading.focus import PDF_REPLY_FULL, focused, showing
from hearth.reading.journal import ReadJournal
from hearth.reading.peer import PEER_PID
from hearth.request_context import client_scope, client_session, glance, request_scope
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate
from tests.support.pdf_builder import PdfBuilder

PAGE = "https://docs.example.org/en/latest/quickstart/"
TEXT = "https://example.org/version.txt"
CSV = "https://example.org/scores.csv"
PDF = "https://example.org/report.pdf"
BOOK = "https://data.example.org/download?id=7"
MARKER = "quillfeather-lantern-ledger"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Browser:
    """The browser read: one more reading each time it is asked, marked `no-store`."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.cache_control: str | None = "no-store"
        self.changes: dict[str, Any] = {}
        self.replaced = False
        self.fails = False

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        self.calls.append(url)
        if self.fails:
            raise RuntimeError("the reader broke")
        text = (
            f"# Quickstart\n\nReading number {len(self.calls)} of {MARKER}. "
            + "Install the package, start the server and send a first request. " * 30
        )
        document = Document(
            url=url,
            final_url=url,
            status="ok",
            markdown=text,
            title="Quickstart",
            tier="browser",
            fetched_at=datetime.now(UTC),
        ).model_copy(update=self.changes)
        headers = {"cache-control": self.cache_control} if self.cache_control else {}
        raw = RawResource(url, url, 200, headers, text.encode(), datetime.now(UTC))
        return ScrapeResult(document, raw=raw, replaced=document if self.replaced else None)


class Site:
    """A fixture server for files read over plain HTTP; every response forbids storing it."""

    def __init__(self) -> None:
        self.requests = 0
        self.pdf = b""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        headers = {"cache-control": "no-store"}
        if request.url.path.endswith(".csv"):
            body = f"City,Score,Note\nDenver,41,{MARKER}\nBoston,50,harbor\n"
            return httpx.Response(200, text=body, headers={**headers, "content-type": "text/csv"})
        if request.url.path.endswith(".pdf"):
            kind = {"content-type": "application/pdf"}
            return httpx.Response(200, content=self.pdf, headers={**headers, **kind})
        body = f"The current version number is {self.requests}. {MARKER}"
        return httpx.Response(200, text=body, headers={**headers, "content-type": "text/plain"})


Make = Callable[..., Awaitable[Engine]]


@pytest.fixture(autouse=True)
def session() -> Iterator[None]:
    """Only a read that names its session is held: here, as from one MCP server."""
    with client_scope(101):
        yield


@pytest.fixture
async def open_engine(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Make]:
    engines: list[Engine] = []

    async def make(
        browser: Browser | None = None,
        *,
        site: Site | None = None,
        passes: PassStore | None = None,
        **cache: int,
    ) -> Engine:
        gate = SchemeGate()
        engine = Engine(
            Settings(
                recovery=RecoverySettings(open_copy=False, archive=False),
                browser_recovery={"enabled": False},
                http_first={"enabled": False},
                cache=CacheSettings(**cache),
            ),
            gate=gate,
            passes=passes,
            unlock_available=False,
            direct=DirectClient(gate, transport=httpx.MockTransport(site or Site())),
        )
        install_browser_read(monkeypatch, engine, browser or Browser())
        engines.append(engine)
        return engine

    yield make
    for engine in engines:
        await engine.close()


async def test_follow_up_reads_of_a_no_store_page_ask_the_site_nothing(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    first = await engine.scrape(PAGE)
    with focused("reading number", 2000):
        asked = await engine.scrape(PAGE)
    again = await engine.scrape(PAGE)
    assert len(browser.calls) == 1
    assert not first.cached and asked.cached and again.cached
    # The same text, so an offset continues where the first reply stopped.
    assert asked.markdown == again.markdown == first.markdown
    assert again.meta["open_page"] == "true" and again.tier == "cache"
    assert again.fetched_at == first.fetched_at


async def test_the_reply_says_the_page_is_still_open(open_engine: Make) -> None:
    engine = await open_engine()
    await engine.scrape(PAGE)
    reply = render_document(await engine.scrape(PAGE))
    assert reply.startswith("Open page · read ") and "fresh=true" in reply
    assert "Cached" not in reply


async def test_a_no_store_text_file_is_asked_once(open_engine: Make) -> None:
    site = Site()
    engine = await open_engine(site=site)
    first = await engine.scrape(TEXT, ScrapeOptions(fallback=False))
    with focused("version number", 1000):
        second = await engine.scrape(TEXT, ScrapeOptions(fallback=False))
    assert site.requests == 1 and second.cached and second.markdown == first.markdown


async def test_a_data_file_answers_another_row_query_from_memory(open_engine: Make) -> None:
    site = Site()
    engine = await open_engine(site=site)
    with focused("Denver", 1000):
        first = await engine.scrape(CSV)
    with focused("Boston", 1000):
        second = await engine.scrape(CSV)
    assert site.requests == 1
    assert "Denver" in first.markdown and "Boston" in second.markdown
    assert second.cached and second.meta["open_page"] == "true"


async def test_a_data_file_read_whole_answers_a_row_query(open_engine: Make) -> None:
    site = Site()
    engine = await open_engine(site=site)
    await engine.scrape(CSV)
    with focused("Boston", 1000):
        rows = await engine.scrape(CSV)
    assert site.requests == 1 and rows.cached and "Boston" in rows.markdown


async def test_a_pdf_read_for_a_question_opens_without_the_question_too(open_engine: Make) -> None:
    site = Site()
    lines = "\n".join(f"Reservoir level {n} metres at the north gauge." for n in range(40))
    site.pdf = PdfBuilder().page().text(72, 100, f"Reservoir report {MARKER}.\n{lines}").build()
    engine = await open_engine(site=site)
    with focused("reservoir", 1000):
        first = await engine.scrape(PDF)
    second = await engine.scrape(PDF)
    assert first.ok and site.requests == 1
    assert second.cached and MARKER in second.markdown


async def test_a_no_store_workbook_answers_a_row_query_from_memory(open_engine: Make) -> None:
    book = Workbook()
    for row in (("City", "Score"), ("Denver", 41), ("Boston", 50)):
        book.active.append(row)
    buffer = BytesIO()
    book.save(buffer)
    browser = Browser()
    browser.changes = {"content_type": "office", "meta": {"workbook": "xlsx"}}

    async def download(
        url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        result = await browser(url, options, deadline)
        headers = {"cache-control": "no-store", "content-type": XLSX}
        body, read_at = buffer.getvalue(), datetime.now(UTC)
        raw = RawResource(url, url, 200, headers, body, read_at, redirect_count=0)
        return ScrapeResult(result.document, raw=raw)

    engine = await open_engine()
    engine.browser_reader.read = download  # type: ignore[method-assign]
    await engine.scrape(BOOK)
    with focused("Boston", 1000):
        rows = await engine.scrape(BOOK)
    assert len(browser.calls) == 1 and rows.ok and "Boston" in rows.markdown


async def test_a_view_derived_from_a_held_pdf_keeps_the_download_it_came_from() -> None:
    pages, options = OpenPages(CacheSettings()), ScrapeOptions()
    searched = Document(
        url=PDF,
        final_url=PDF,
        status="ok",
        markdown="Reservoir level 4 metres at the north gauge. " * 40,
        tier="direct",
        content_type="pdf",
        meta={"pdf_search": "true"},
        fetched_at=datetime.now(UTC),
    )
    await pages.put(PDF, options, searched, source=b"the download")
    # What a read without a question stores, made from the same bytes (cache/store.py).
    view = searched.model_copy(update={"meta": {}})
    await pages.put(PDF, options, view, expires=time.time() + 300)
    held = await pages.input_for(PDF, options, searched)
    await pages.close()
    assert held is not None and held[0] == b"the download"


async def test_the_rest_of_a_held_pdf_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    pages, options, parsed = OpenPages(CacheSettings()), ScrapeOptions(), []
    short = Document(
        url=PDF,
        final_url=PDF,
        status="ok",
        markdown="Reservoir level 4 metres at the north gauge. " * 40,
        tier="direct",
        content_type="pdf",
        meta={"pdf_first_page": "1", "pdf_last_page": "4", "pdf_pages": "20"},
        diagnostics=Diagnostics(warnings=("pdf_partial", PDF_REPLY_FULL)),
        fetched_at=datetime.now(UTC),
    )

    def view(held: Document, body: bytes, options: ScrapeOptions, searching: bool) -> Document:
        parsed.append(body)
        whole = {**held.meta, "pdf_last_page": "20"}
        text = held.markdown + "The last page."
        return held.model_copy(
            update={"markdown": text, "meta": whole, "diagnostics": Diagnostics()}
        )

    monkeypatch.setattr(cache_inputs, "pdf_view", view)
    await pages.put(PDF, options, short, source=b"the download")
    with showing(1000):
        covered = await pages.get(PDF, options)
    first, second = await pages.get(PDF, options), await pages.get(PDF, options)
    assert covered is not None and covered.meta["pdf_last_page"] == "4"
    assert first is not None and first.markdown.endswith("The last page.")
    assert second is not None and second.markdown == first.markdown
    assert parsed == [b"the download"]


async def test_fresh_reloads_and_the_new_reading_is_the_one_held(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    await engine.scrape(PAGE)
    reloaded = await engine.scrape(PAGE, ScrapeOptions(fresh=True))
    later = await engine.scrape(PAGE)
    assert len(browser.calls) == 2 and "number 2" in reloaded.markdown and not reloaded.cached
    assert later.cached and later.markdown == reloaded.markdown


async def test_a_reload_that_fails_leaves_no_old_page_open(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    await engine.scrape(PAGE)
    assert (await engine.scrape(PAGE)).cached
    browser.fails = True
    assert not (await engine.scrape(PAGE, ScrapeOptions(fresh=True))).ok
    assert engine.open_pages.held_pages == 0


async def test_a_held_page_ends_five_minutes_after_it_was_read(
    open_engine: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    now = [time.time()]
    monkeypatch.setattr(engine.open_pages, "_clock", lambda: now[0])
    await engine.scrape(PAGE)
    now[0] += 200
    assert (await engine.scrape(PAGE)).cached
    now[0] += 101  # 301 s after the read: using it at 200 s did not extend it
    assert not (await engine.scrape(PAGE)).cached
    assert len(browser.calls) == 2


async def test_the_memory_is_released_on_time_without_another_read(open_engine: Make) -> None:
    engine = await open_engine(open_page_s=1)
    await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 1
    await asyncio.sleep(1.4)
    assert engine.open_pages.held_pages == 0


async def test_closing_the_engine_releases_every_page(open_engine: Make) -> None:
    engine = await open_engine()
    await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 1
    await engine.close()
    assert engine.open_pages.held_pages == 0


async def test_the_oldest_page_goes_first_when_the_hold_is_full(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser, open_pages=2)
    first, second, third = (f"{PAGE}{name}" for name in ("one", "two", "three"))
    for url in (first, second, third):
        await engine.scrape(url)
    assert engine.open_pages.held_pages == 2
    assert (await engine.scrape(second)).cached and (await engine.scrape(third)).cached
    assert not (await engine.scrape(first)).cached
    assert len(browser.calls) == 4


@pytest.mark.parametrize(
    "limits",
    [{"open_page_s": 0}, {"open_pages": 0}, {"open_pages_bytes": 0}, {"open_pages_bytes": 1500}],
    ids=["no-time", "no-pages", "no-bytes", "larger-than-the-bound"],
)
async def test_the_hold_can_be_turned_off_and_is_bounded_in_size(
    open_engine: Make, limits: dict[str, int]
) -> None:
    browser = Browser()
    engine = await open_engine(browser, **limits)
    for _ in range(2):
        assert not (await engine.scrape(PAGE)).cached
    assert len(browser.calls) == 2 and engine.open_pages.held_pages == 0


@pytest.mark.parametrize(
    "unsafe",
    [
        {"tier": "connected_browser"},
        {"tier": "fallback"},
        {"tier": "browser_recovery"},
        {"status": "blocked"},
        {"status": "error"},
        {"diagnostics": {"warnings": ("incomplete: awaiting data",)}},
        "replaced",
    ],
    ids=["signed-in", "fallback", "recovered", "blocked", "failed", "awaiting", "replaced"],
)
async def test_a_reading_that_is_not_safe_to_answer_again_is_not_held(
    open_engine: Make, unsafe: dict[str, Any] | str
) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    await engine.scrape(f"{PAGE}public")
    assert engine.open_pages.held_pages == 1  # the control: an ordinary public read is held
    if unsafe == "replaced":
        browser.replaced = True
    elif isinstance(unsafe, dict) and "diagnostics" in unsafe:
        browser.changes = {"diagnostics": Diagnostics(warnings=(AWAITING_DATA,))}
    else:
        assert isinstance(unsafe, dict)
        browser.changes = unsafe
    await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 1


async def test_a_page_read_with_a_stored_pass_is_not_held(
    open_engine: Make, tmp_path: Path
) -> None:
    store = PassStore(tmp_path / "passes.json")
    cookie = StoredCookie(
        "cf_clearance", "token", ".docs.example.org", "/", time.time() + 3600, True, True, "Lax"
    )
    store.save("docs.example.org", ["docs.example.org"], [cookie])
    engine = await open_engine(passes=store)
    await engine.scrape("https://docs.example.net/open/")
    assert engine.open_pages.held_pages == 1
    await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 1


async def test_reads_that_name_no_session_always_ask_the_server(open_engine: Make) -> None:
    browser, site = Browser(), Site()
    engine = await open_engine(browser, site=site)
    held = await engine.scrape(PAGE)
    with client_scope(None):  # the CLI, or a connection that does not say which process it is
        first, second = await engine.scrape(PAGE), await engine.scrape(PAGE)
        assert not first.cached and not second.cached
        for query in ("Denver", "Boston"):
            with focused(query, 1000):
                assert not (await engine.scrape(CSV)).cached
        assert not (await engine.scrape(TEXT)).cached
        assert not (await engine.scrape(TEXT)).cached
    assert len(browser.calls) == 3 and site.requests == 4
    assert engine.open_pages.held_pages == 1
    assert (await engine.scrape(PAGE)).markdown == held.markdown  # the session's own is still open


async def test_each_client_session_holds_its_own_pages(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser)

    async def read(session: int | None) -> Document:
        with client_scope(session):
            return await engine.scrape(PAGE)

    first = await read(101)
    assert (await read(101)).cached
    other = await read(202)
    assert not other.cached and "number 2" in other.markdown
    assert (await read(202)).markdown == other.markdown
    assert (await read(101)).markdown == first.markdown  # its own open page, unchanged
    assert len(browser.calls) == 2


async def test_a_newer_reading_the_cache_keeps_releases_every_held_copy(open_engine: Make) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    with client_scope(101):
        await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 1
    browser.cache_control = None
    with client_scope(202):
        await engine.scrape(PAGE)
    assert engine.open_pages.held_pages == 0


async def test_batch_and_evidence_reads_use_the_open_page_and_a_crawl_does_not(
    open_engine: Make,
) -> None:
    browser = Browser()
    engine = await open_engine(browser)
    await engine.scrape(PAGE)
    with request_scope("batch"):
        assert (await engine.scrape(PAGE)).cached
    with request_scope("batch"), glance():  # how an `evidence` call reads a named page
        assert (await engine.scrape(PAGE)).cached
    with request_scope("crawl"):  # a crawl writes its pages to disk
        assert not (await engine.scrape(PAGE)).cached
    assert len(browser.calls) == 2


def _files_quoting(folder: Path, marker: bytes) -> tuple[list[Path], list[Path]]:
    files = [path for path in folder.rglob("*") if path.is_file()]
    return files, [path for path in files if marker in path.read_bytes()]


async def test_nothing_of_a_held_page_reaches_the_home_folder(
    open_engine: Make, tmp_path: Path
) -> None:
    engine = await open_engine()
    await engine.scrape(PAGE)
    with focused("reading number", 1000):
        assert (await engine.scrape(PAGE)).cached
    with focused("Denver", 1000):
        await engine.scrape(CSV)
    with focused("Boston", 1000):
        assert (await engine.scrape(CSV)).cached
    await engine.close()
    files, quoting = await asyncio.to_thread(_files_quoting, tmp_path, MARKER.encode())
    assert any(path.name == "cache.db" for path in files)
    assert quoting == []


@pytest.mark.parametrize(("source", "expected"), [("mcp", 4321), ("cli", None)])
async def test_the_daemon_holds_pages_per_mcp_session(
    tmp_path: Path, source: str, expected: int | None
) -> None:
    journal = ReadJournal(tmp_path / "reads")
    app = FastAPI(dependencies=[Depends(journal.bind)])

    @app.post("/v1/scrape")
    async def scrape() -> dict[str, int | None]:
        return {"session": client_session.get()}

    async def identified(scope: Any, receive: Any, send: Any) -> None:
        await app({**scope, PEER_PID: 4321}, receive, send)

    transport = httpx.ASGITransport(identified)
    async with httpx.AsyncClient(transport=transport, base_url="http://hearth") as client:
        reply = await client.post("/v1/scrape", json={"source": source})
    await journal.drain()
    assert reply.json() == {"session": expected}
