"""How an archived copy is opened: its HTML over plain HTTP, else Chrome with what brings text."""

import time
from types import SimpleNamespace

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.archive import wayback
from hearth.engine.browser.ad_hosts import AdBlock
from hearth.engine.browser.fetch import BrowserFetch
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.request_context import text_only, text_only_scope
from tests.unit.engine.test_ad_hosts import _CountingGate, _paused
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, ON, Site, browser_document
from tests.unit.engine.test_recovery_router import PublicGate

PAGE = HOST + "/guide"
STAMP = "20261116170239"
COPY = f"https://web.archive.org/web/{STAMP}if_/{PAGE}"
SHELL = "<!doctype html><html><head><title>Failover</title></head><body><div id=app></div></body>"


def refused() -> Document:
    block = BlockInfo(kind="cloudflare_challenge", evidence="Just a moment", suggestion="x")
    return browser_document(PAGE).model_copy(
        update={"status": "blocked", "block": block, "markdown": ""}
    )


async def copied(
    monkeypatch: pytest.MonkeyPatch, answer: httpx.Response, options: ScrapeOptions | None = None
) -> tuple[Document | None, Site, list[bool]]:
    """The copy of a refused page, what was asked, and whether each render was text only."""
    site = Site(monkeypatch, lambda _: answer)
    snapshot = wayback.Snapshot(STAMP, PAGE)
    modes: list[bool] = []

    async def named(url: str, lookup: object, lookup_s: float) -> wayback.Snapshot:
        return snapshot

    monkeypatch.setattr("hearth.engine.archive.routes._snapshot", named)
    async with Engine(ON, gate=PublicGate(), passes=None, unlock_available=False) as engine:
        render = engine.browser_reader.read

        async def seen(url: str, *args: object, **extra: object) -> object:
            if url == PAGE:
                return SimpleNamespace(document=refused(), stop_recovery=False)
            modes.append(text_only.get())
            return await render(url, *args, **extra)  # type: ignore[arg-type]

        monkeypatch.setattr(engine.browser_reader, "read", seen)
        failed = SimpleNamespace(document=refused(), note=None)
        found = await engine.page_recovery.copies._search(
            PAGE,
            options or ScrapeOptions(),
            time.monotonic() + 20,
            failed,  # type: ignore[arg-type]
        )
        record = await engine.http_first.store.get(COPY)
        assert not record.streak and not record.trusted  # a stored page says nothing of the host
        assert not engine.http_first.refusals.recent(COPY)
    document = getattr(found, "document", None)
    return (None if document is None or not document.ok else document), site, modes


async def test_a_copy_whose_html_holds_the_page_is_not_rendered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document, site, modes = await copied(monkeypatch, httpx.Response(200, html=ARTICLE))
    assert document is not None and "promotes the standby" in document.markdown
    assert site.requests == [COPY] and modes == []
    assert "archived_copy" in document.diagnostics.warnings and document.url == PAGE
    assert document.meta["html_source"] == "http_copy"
    assert "via plain HTTP" in render_header(document)


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(200, html=SHELL), httpx.Response(503, text="busy"), httpx.Response(403)],
    ids=["shell", "busy", "refused"],
)
async def test_a_copy_its_html_cannot_answer_is_rendered_for_its_text(
    answer: httpx.Response, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, site, modes = await copied(monkeypatch, answer)
    assert document is not None and document.tier == "browser"
    assert site.requests == [COPY] and site.renders == [COPY] and modes == [True]


async def test_a_copy_wanted_with_its_pictures_is_rendered_with_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = ScrapeOptions(include_images=True)
    _, site, modes = await copied(monkeypatch, httpx.Response(200, html=ARTICLE), options)
    assert site.requests == [] and site.renders == [COPY] and modes == [False]


@pytest.mark.parametrize("copy", [True, False])
async def test_only_a_copy_is_rendered_without_pictures_and_fonts(copy: bool) -> None:
    gate = _CountingGate()
    with text_only_scope(copy):
        fetch = BrowserFetch(SimpleNamespace(), gate, "http://127.0.0.1/a")  # type: ignore[arg-type]
    fetch._main_frame = "main"
    kinds = ("Image", "Font", "Media", "Script", "Stylesheet", "XHR")
    commands = await _paused(fetch, [(kind, f"http://127.0.0.1/{kind}", kind) for kind in kinds])
    refused = {params["requestId"] for name, params in commands if name == "Fetch.failRequest"}
    assert refused == ({"Image", "Font", "Media"} if copy else set())


def test_an_archived_tracker_is_refused_by_the_host_it_was_stored_from() -> None:
    block = AdBlock(frozenset({"doubleclick.net"}), COPY)
    archive = f"https://web.archive.org/web/{STAMP}"
    assert not block.refuses(COPY, main_document=True)
    assert block.refuses(f"{archive}js_/https://ad.doubleclick.net/gpt.js", main_document=False)
    assert not block.refuses(f"{archive}js_/{HOST}/app.js", main_document=False)
