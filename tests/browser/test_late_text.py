"""A page read before its own text came is read again in the same tab, never loaded again."""

import contextlib
import time
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler

import pytest
from tests.support.loopback_site import serve_loopback

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser

ARTICLE = "The harbour ferry leaves the north pier every forty minutes until late October."
STORY = f"<h1>Ferry times</h1><p>{ARTICLE}</p><p>Bicycles travel free on the lower deck.</p>"
# Menus in plain elements, as a script-drawn site has them: text on screen, none of it the page's.
MENUS = """<title>Ferry times</title><body><div class="header"><button>Try it</button>
<button>Download</button></div><div id="root"></div><div class="footer"><button>Terms</button>
</div>"""
PAGES = {
    # The load event has fired and the menus are still while the article is on its way.
    "/menus": MENUS
    + """<script>fetch('/article').then(r => r.text()).then(text => {
        document.getElementById('root').innerHTML = text; });</script>""",
    # A page without text that posts when its grace ends, then puts another page in its place.
    "/replaced": """<title>Ferry times</title><body><script>setTimeout(async () => {
        await fetch('/work', {method: 'POST', body: 'x'}); location.href = '/story'; }, 2300);
        </script>""",
    "/story": f"<title>Ferry times</title><main>{STORY}</main>",
    "/blank": "<title>Ferry times</title><body></body>",
    "/polls": "<title>Ferry times</title><body><script>setInterval(() => fetch('/poll'), 300);"
    "</script>",
    "/hangs": "<title>Ferry times</title><body><script>fetch('/never');</script>",
}
SECONDS = {"/article": 1.5, "/work": 1.0, "/never": 20.0}
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, timeout_s=20)


@pytest.fixture
def site() -> Iterator[tuple[str, Counter[str]]]:
    asked: Counter[str] = Counter()

    class Site(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            asked[self.path] += 1
            time.sleep(SECONDS.get(self.path, 0))
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(PAGES.get(self.path, STORY).encode())

        do_GET = do_POST = _answer

        def log_message(self, *args: object) -> None:
            pass

    with serve_loopback(Site) as port:
        yield f"http://127.0.0.1:{port}", asked


async def read(url: str) -> tuple[Document, float]:
    async with Engine(Settings(http_first={"enabled": False}), passes=None) as engine:
        await engine.scrape(url.rsplit("/", 1)[0] + "/story", OPTIONS)  # Chrome is running
        start = time.monotonic()
        document = await engine.scrape(url, OPTIONS)
    return document, time.monotonic() - start


@pytest.mark.parametrize("path", ["/menus", "/replaced"])
async def test_text_that_comes_after_an_empty_reading_is_read(
    site: tuple[str, Counter[str]], path: str
) -> None:
    root, asked = site
    document, _ = await read(root + path)
    assert document.ok, document.block
    assert ARTICLE in document.markdown
    assert asked[path] == 1


async def test_an_empty_page_that_asks_for_nothing_is_not_waited_for(
    site: tuple[str, Counter[str]],
) -> None:
    root, asked = site
    document, seconds = await read(root + "/blank")
    assert document.block is not None and document.block.kind == "not_rendered"
    assert asked["/blank"] == 1 and seconds < 4.5


@pytest.mark.parametrize("path", ["/hangs", "/polls"])
async def test_an_empty_page_that_stays_busy_is_given_up(
    site: tuple[str, Counter[str]], path: str
) -> None:
    root, asked = site
    document, seconds = await read(root + path)
    assert document.block is not None and document.block.kind == "not_rendered"
    assert asked[path] == 1 and seconds < 8.5
