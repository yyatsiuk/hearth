"""Text that a page fades in when it comes into view is read even when the scroll pass outran it."""

import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler

import pytest
from tests.support.loopback_site import serve_loopback

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser

LINES = [
    f"Pier {n} of the harbour was rebuilt in stone after the storm and has carried the ferry "
    f"to island number {n} ever since that winter."
    for n in range(1, 41)
]
BLOCKS = "".join(f'<section class="block"><p>{line}</p></section>' for line in LINES)
STYLE = """<style>body{margin:0} .block{height:100px;opacity:0;transform:translateY(20px)}
.block.on{opacity:1;transform:none;transition:opacity .3s}</style>"""
# Each block is reported once, and only in the upper half of the window: a pass that moves a
# whole window at a time never shows the blocks that stop in the lower half.
REVEAL = """<script>const seen = new IntersectionObserver(found => found.forEach(entry => {
    if (entry.isIntersecting) { entry.target.classList.add('on'); seen.unobserve(entry.target); }
}), {rootMargin: '0px 0px -50% 0px'});
document.querySelectorAll('.block').forEach(block => seen.observe(block));</script>"""
# Below the article, so that its last blocks can reach the upper half too.
TAIL = '<div style="height:100vh"></div>'
SECRET = "This paragraph is held at opacity zero for good and no reader of the page ever sees it."
HIDDEN = "".join(f'<p style="opacity:0;height:100px">{SECRET} Copy {n}.</p>' for n in range(30))
SHOWN = "".join(f'<p style="height:100px">{line}</p>' for line in LINES)
PAGES = {
    "/fades": f"<title>Piers</title>{STYLE}<main><h1>Piers</h1>{BLOCKS}</main>{TAIL}{REVEAL}",
    "/hides": f"<title>Piers</title><main><h1>Piers</h1>{SHOWN}{HIDDEN}</main>",
}
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, timeout_s=20)


@pytest.fixture
def site() -> Iterator[str]:
    class Site(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGES.get(self.path, "<title>Up</title><p>Up.</p>").encode())

        def log_message(self, *args: object) -> None:
            pass

    with serve_loopback(Site) as port:
        yield f"http://127.0.0.1:{port}"


async def read(url: str) -> tuple[Document, float]:
    async with Engine(Settings(http_first={"enabled": False}), passes=None) as engine:
        await engine.scrape(url.rsplit("/", 1)[0] + "/up", OPTIONS)  # Chrome is running
        start = time.monotonic()
        document = await engine.scrape(url, OPTIONS)
    return document, time.monotonic() - start


async def test_blocks_the_scroll_pass_jumped_over_are_read_in_order(site: str) -> None:
    document, _ = await read(site + "/fades")
    assert document.ok, document.block
    places = [document.markdown.find(line) for line in LINES]
    assert [n for n, at in enumerate(places, 1) if at < 0] == []
    assert places == sorted(places)


async def test_text_held_invisible_for_good_stays_out(site: str) -> None:
    document, seconds = await read(site + "/hides")
    assert LINES[-1] in document.markdown
    assert SECRET not in document.markdown
    assert seconds < 8
