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
# The list stands clear of the top of the window, where links are taken for the site's menu.
THIN = """<title>Ferry times</title><body><main style="margin-top:60px"><h1>Harbour notes</h1><ul>
<li><a href="/about">About the harbour</a></li><li><a href="/source">Source</a></li></ul></main>"""
HELP = " ".join(["Choose a pier, then a day, and the list below shows every crossing."] * 8)
SHELL = f"""<title>Ferry times</title><body><div id="shell" style="opacity:0"><h1>Ferry times</h1>
<p>{HELP}</p></div><div id="root"></div><script>
const get = path => fetch(path).then(r => r.text());
get('SECOND').then(() => {{ const longer = document.createElement('div');
    longer.style.minHeight = '9000px'; longer.innerHTML = '<p>{HELP} {HELP}</p>';
    shell.append(longer); }});
get('TEXT').then(text => {{ shell.style.opacity = 1; root.innerHTML = text + '<p>{HELP} {HELP}</p>';
}});</script>"""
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
    # A documentation page: its title and links are read, its text is its own data on the way.
    "/thin": THIN + "<script>fetch('/article').then(r => r.text()).then(text => {"
    " document.querySelector('main').insertAdjacentHTML('beforeend', text); });</script>",
    "/thin-hangs": THIN + "<script>fetch('/never');</script>",
    # Its shell stays faded out, grows after a second, and shows its text long after that.
    "/shell": SHELL.replace("SECOND", "/longer").replace("TEXT", "/ledger"),
    # The first part of the text is drawn while the rest is still asked for.
    "/parts": """<title>Ferry times</title><body><div id="root"></div><script>
        const get = path => fetch(path).then(r => r.text());
        get('/first').then(text => { root.innerHTML = text + '<div id="more"></div>';
            get('/article').then(rest => { more.innerHTML = rest; }); });
        </script>""",
    # The same after a frame of a few words instead of an empty page.
    "/frame-parts": f"""<title>Ferry times</title><body><div id="shell" style="opacity:0">
        <h1>Ferry times</h1><p>{HELP}</p></div><div id="root"></div><script>
        const get = path => fetch(path).then(r => r.text());
        get('/first').then(text => {{ shell.style.opacity = 1;
            root.innerHTML = text + '<p>{HELP}</p><div id="more"></div>';
            get('/article').then(rest => {{ more.innerHTML = rest; }}); }});</script>""",
    "/first": f"<h1>Crossings</h1><p>{HELP}</p>",
    "/hangs": "<title>Ferry times</title><body><script>fetch('/never');</script>",
}
SECONDS = {"/article": 1.5, "/work": 1.0, "/never": 20.0, "/first": 2.8}
SECONDS |= {"/longer": 1.5, "/ledger": 10.0}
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


@pytest.mark.parametrize(
    "path", ["/menus", "/replaced", "/thin", "/shell", "/parts", "/frame-parts"]
)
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


async def test_a_short_page_whose_data_never_comes_is_given_as_it_is(
    site: tuple[str, Counter[str]],
) -> None:
    root, asked = site
    document, seconds = await read(root + "/thin-hangs")
    assert document.ok and "About the harbour" in document.markdown
    assert asked["/thin-hangs"] == 1 and seconds < 8.5
