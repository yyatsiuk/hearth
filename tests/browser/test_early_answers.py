"""A query answered while its page still loads, in real Chrome (docs/DESIGN.md 5, Early answers)."""

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import ClassVar

import pytest
from tests.support.early_calls import LATER, ask
from tests.support.loopback_site import serve_loopback

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document
from hearth.reading.continuation import READ_WHILE_LOADING as META

pytestmark = pytest.mark.browser

LEAVES = "The evening ferry leaves the north pier at 19:40 on weekdays."
TIMES = "<p>The harbour master writes the board by hand each morning and rings a bell.</p>" * 12
# The spinner holds the settling until the late text has come.
SPINNER = '<div id="wait" role="progressbar" style="width:40px;height:40px">.</div>'
LATE = """<script>setTimeout(() => {
  document.querySelector('#wait').remove();
  document.querySelector('main').insertAdjacentHTML('beforeend', '<p>%s</p>');
}, 2500)</script>"""


def _html(text: str, late: str = LATE % LATER) -> str:
    return (
        "<!doctype html><html><head><title>Ferry times</title></head><body><main>"
        f"<h1>Ferry times</h1><p>{text}</p>{TIMES}{SPINNER}</main>{late}</body></html>"
    )


PAGES = {
    "/ferry": _html(LEAVES),
    "/no-store": _html(LEAVES),
    "/private": _html(LEAVES),
    # Its passage changes with every look until the page is still.
    "/moving": _html(
        '<span id="t"></span>',
        "<script>let n = 0; const t = setInterval(() => {"
        "document.querySelector('#t').textContent ="
        "`The evening ferry leaves the north pier at 19:40 on weekdays, count ${++n}.`;"
        "if (n === 25) { clearInterval(t); document.querySelector('#wait').remove(); }"
        "}, 100)</script>",
    ),
    "/check": "<!doctype html><title>Just a moment...</title><p>Checking the evening ferry that "
    "leaves the north pier</p>",
    # Its menus name everything the question asks for; its own text comes after an empty reading.
    "/menus": "<!doctype html><title>Ferry times</title><body><div class='header'>"
    + "<button>Evening ferry</button><button>Leaves the north pier</button>" * 25
    + "</div><div id='root'></div><script>fetch('/article').then(r => r.text()).then(text => {"
    "document.getElementById('root').innerHTML = text; })</script></body>",
    # Its passage stands, then the page empties itself and draws its text again.
    "/redrawn": _html(
        LEAVES,
        "<script>setTimeout(async () => { document.body.innerHTML = '';"
        "document.body.innerHTML = await (await fetch('/article')).text(); }, 2000)</script>",
    ),
    "/article": f"<main><h1>Ferry times</h1><p>{LEAVES}</p>{TIMES}<p>{LATER}</p></main>",
    # Its passage stands for a moment on a page that is giving way to another.
    "/leaving": _html(
        LEAVES, "<script>setTimeout(() => { location.href = '/slow-other' }, 200)</script>"
    ),
    "/slow-other": _html("The library opens at nine."),
    "/other": _html("The library opens at nine."),
}


class Site(BaseHTTPRequestHandler):
    asked: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        body = PAGES.get(self.path, "").encode()
        self.asked.append(self.path)
        time.sleep({"/article": 1.5, "/slow-other": 2.0}.get(self.path, 0))
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if self.path in {"/no-store", "/private"}:
            self.send_header("Cache-Control", self.path.removeprefix("/"))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    Site.asked.clear()
    with serve_loopback(Site) as port:
        yield f"http://localhost:{port}"


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[Engine]:
    async with Engine(Settings(browser={"max_tabs": 1}, http_first={"enabled": False})) as engine:
        yield engine


async def _finished(engine: Engine) -> None:
    async with asyncio.timeout(15):
        while len(engine.finishing):  # noqa: ASYNC110 - the registry has no event to wait for
            await asyncio.sleep(0.02)


async def _timed(engine: Engine, url: str) -> tuple[float, Document]:
    began = time.monotonic()
    document = await ask(engine, url=url)
    return time.monotonic() - began, document


async def test_the_passage_answers_and_the_finished_page_is_stored(
    engine: Engine, site: str
) -> None:
    await ask(engine, url=site + "/other")  # Chrome's start is not the read
    await _finished(engine)
    took, early = await _timed(engine, site + "/ferry")
    assert early.meta.get(META) == "true" and LEAVES in early.markdown
    assert LATER not in early.markdown and took < 2.2, took
    again = await ask(engine, url=site + "/ferry")
    assert again.cached and LATER in again.markdown and META not in again.meta
    assert Site.asked.count("/ferry") == 1


async def test_a_passage_that_changes_is_answered_when_the_page_is_finished(
    engine: Engine, site: str
) -> None:
    document = await ask(engine, url=site + "/moving")
    assert document.ok and META not in document.meta and "count 25" in document.markdown


async def test_a_no_store_page_answers_early_and_stays_with_its_session(
    engine: Engine, site: str
) -> None:
    early = await ask(engine, url=site + "/no-store", session=1)
    assert early.meta.get(META) == "true"
    await _finished(engine)
    assert (await ask(engine, url=site + "/no-store", session=1)).cached
    assert Site.asked.count("/no-store") == 1
    assert not (await ask(engine, url=site + "/no-store", session=2)).cached
    assert Site.asked.count("/no-store") == 2


async def test_a_private_page_answers_early(engine: Engine, site: str) -> None:
    assert (await ask(engine, url=site + "/private")).meta.get(META) == "true"


async def test_menus_that_name_the_question_are_no_answer(engine: Engine, site: str) -> None:
    document = await ask(engine, url=site + "/menus")
    assert document.ok and LEAVES in document.markdown
    assert Site.asked.count("/menus") == 1


async def test_text_that_comes_late_behind_the_reply_is_in_the_finished_page(
    engine: Engine, site: str
) -> None:
    early = await ask(engine, url=site + "/redrawn")
    assert early.meta.get(META) == "true" and LATER not in early.markdown
    again = await ask(engine, url=site + "/redrawn")
    assert again.cached and LATER in again.markdown
    assert Site.asked.count("/redrawn") == 1


async def test_a_page_giving_way_to_another_is_no_answer(engine: Engine, site: str) -> None:
    document = await ask(engine, url=site + "/leaving")
    assert "The library opens at nine." in document.markdown and LEAVES not in document.markdown


async def test_a_visitor_check_is_no_answer(engine: Engine, site: str) -> None:
    document = await ask(engine, url=site + "/check", timeout_s=6)
    assert not document.ok and META not in document.meta


async def test_the_only_tab_goes_to_the_next_read_at_once(engine: Engine, site: str) -> None:
    await ask(engine, url=site + "/other")
    await _finished(engine)
    early = await ask(engine, url=site + "/ferry")
    assert early.meta.get(META) == "true"
    began = time.monotonic()
    await ask(engine, url=site + "/other", fresh=True)
    assert len(engine.finishing) <= 1
    assert time.monotonic() - began < 6
    assert (await ask(engine, url=site + "/ferry")).meta.get(META) == "true", "nothing was stored"
