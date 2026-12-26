"""A page that replaces itself while it is read (docs/DESIGN.md section 5)."""

from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest
from playwright.async_api import Page
from tests.support.loopback_site import serve_loopback

from conftest import PAGES
from hearth.engine import Engine, core
from hearth.engine.browser import settle
from hearth.engine.browser.reader_world import ReaderWorld
from hearth.engine.snapshot import cdp_reply, direct_line
from hearth.engine.snapshot import page as snapshot_page
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser


def _essay(word: str) -> str:
    paragraph = f"<p>{word} " + "plain essay prose " * 30 + "</p>"
    return f"<main><h1>{word}</h1>{paragraph * 30}</main>"


async def _move(page: Page, url: str) -> None:
    async with page.expect_navigation(wait_until="commit"):
        await page.evaluate("url => setTimeout(() => location.replace(url))", url)


class _Mover:
    """Replaces the page as the chosen call begins, so that call meets a dead document."""

    def __init__(self, targets: list[str], *, endless: bool = False) -> None:
        self.targets = targets
        self.endless = endless  # after the targets, reload on every call
        self.moves = 0

    async def __call__(self, page: Page) -> None:
        if self.moves < len(self.targets):
            await _move(page, self.targets[self.moves])
        elif self.endless:
            await _move(page, page.url)
        else:
            return
        self.moves += 1


def _during_evaluate(monkeypatch: pytest.MonkeyPatch, script: str, mover: _Mover) -> None:
    original: Callable[..., Awaitable[Any]] = ReaderWorld.evaluate

    async def evaluate(world: ReaderWorld, function: str, *args: str | float) -> Any:
        if function == script:
            await mover(world.page)
        return await original(world, function, *args)

    monkeypatch.setattr(ReaderWorld, "evaluate", evaluate)


def _during_capture(monkeypatch: pytest.MonkeyPatch, mover: _Mover, pages: list[Page]) -> None:
    opened = direct_line.open_session
    send = cdp_reply.send_unwrapped

    async def open_session(page: Page) -> Any:
        pages.append(page)
        return await opened(page)

    async def send_unwrapped(*args: Any) -> Any:
        await mover(pages[-1])
        return await send(*args)

    monkeypatch.setattr(snapshot_page, "open_session", open_session)
    monkeypatch.setattr(snapshot_page, "send_unwrapped", send_unwrapped)


async def _read(server: str, monkeypatch: pytest.MonkeyPatch, budget_s: float = 30) -> Document:
    for name, word in (("first", "Original"), ("second", "Interim"), ("third", "Arrived")):
        monkeypatch.setitem(PAGES, f"/moving-{name}", _essay(word))
    async with Engine() as engine:
        return await engine.scrape(
            server + "/moving-first", ScrapeOptions(fresh=True, timeout_s=budget_s)
        )


# A navigation during capture raises nothing: the capture holds the page that came.
@pytest.mark.parametrize(
    ("phase", "moves"),
    [("settling", 1), ("settling", 2), ("scroll", 1), ("scroll", 2), ("capture", 1)],
)
async def test_the_page_that_came_instead_is_read(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, phase: str, moves: int
) -> None:
    targets = [f"{fixture_server}/moving-{name}" for name in ("second", "third")][-moves:]
    mover = _Mover(targets)
    if phase == "capture":
        _during_capture(monkeypatch, mover, [])
    else:
        script = settle._SAMPLE if phase == "settling" else settle._STEP
        _during_evaluate(monkeypatch, script, mover)
    doc = await _read(fixture_server, monkeypatch)
    assert mover.moves == moves
    assert doc.ok, doc.error
    assert "Arrived plain essay" in doc.markdown


async def test_a_page_that_never_stops_reloading_is_named(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _during_evaluate(monkeypatch, settle._SAMPLE, _Mover([], endless=True))
    doc = await _read(fixture_server, monkeypatch, budget_s=20)
    assert doc.status == "error"
    assert doc.block is not None and doc.block.kind == "page_reloading"
    assert "kept reloading" in (doc.error or "")
    assert doc.block.suggestion and "network" not in doc.block.suggestion


class _Refusing(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        refused = self.path == "/refused"
        body = b"<title>Just a moment...</title>" if refused else _essay("Original").encode()
        self.send_response(403 if refused else 200)
        if refused:
            self.send_header("cf-mitigated", "challenge")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def test_a_check_that_keeps_reloading_is_reported_as_a_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with serve_loopback(_Refusing) as port:
        server = f"http://127.0.0.1:{port}"
        mover = _Mover([f"{server}/refused"], endless=True)
        _during_evaluate(monkeypatch, settle._SAMPLE, mover)
        options = ScrapeOptions(fresh=True, timeout_s=20, browser_recovery=False)
        async with Engine() as engine:
            doc = await engine.scrape(f"{server}/start", options)
    assert doc.status == "blocked", doc.error
    assert doc.block is not None and doc.block.kind == "cloudflare_challenge"


# The shape of a site's own check in Chrome: no title, the request in the first block.
_OWN_CHECK = (
    "<div>Нам нужно убедиться, что запросы отправляете именно вы, а не робот.</div>"  # noqa: RUF001
    "<div>Пожалуйста, решите проверку, чтобы открыть сайт.</div>"
    "<div>Ваш IP: <b>203.0.113.9</b></div><div>Почему появилась эта проверка?</div>"
    "<div>Возможные причины:</div>"
    "<ul><li>Расширение блокирует javascript в вашем браузере</li></ul>"
)


@pytest.mark.parametrize("mode", ["python", "rust"])
async def test_a_site_s_own_check_is_reported_as_one(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, mode: core.Mode
) -> None:
    monkeypatch.setitem(PAGES, "/own-check", _OWN_CHECK)
    options = ScrapeOptions(fresh=True, browser_recovery=False)
    async with Engine() as engine:
        assert core.use(mode) is None
        try:
            doc = await engine.scrape(fixture_server + "/own-check", options)
            counts = core.counts()
        finally:
            core.use("python")
            core.reset_counts()
    assert doc.status == "blocked", doc.status
    assert doc.block is not None and doc.block.kind == "waf_generic"
    assert mode == "python" or counts.get("read")
