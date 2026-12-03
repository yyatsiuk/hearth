"""Requests to listed ad hosts never leave Chrome; the article and the page itself still read.

Chrome is told to resolve the listed names to the local fixture server, so with the switch
off the same requests do arrive there.
"""

import contextlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import pytest
from tests.support.engine_defaults import NullCache

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser import driver as browser
from hearth.engine.browser.ad_hosts import listed, listed_hosts
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

SCRIPT_HOST = "securepubads.g.doubleclick.net"
FRAME_HOST = "ib.adnxs.com"
ARTICLE = """<!doctype html><html lang="en"><head><title>Harbour article</title>
<script src="http://{script}:{port}/ad/gpt.js"></script></head><body><main>
<h1>Harbour article</h1>
<p>The harbour master opens the lock gates two hours before high water, and every vessel
waiting in the outer basin is called in by radio in the order it arrived.</p>
<p>Pilots board the larger ships at the fairway buoy, and the tugs take their lines once the
bow passes the breakwater, so the whole passage takes about forty minutes.</p>
<iframe src="http://{frame}:{port}/ad/frame" width="300" height="250"></iframe>
</main></body></html>"""
AD_SCRIPT = (
    b"document.addEventListener('DOMContentLoaded', () => document.querySelector('main')"
    b".insertAdjacentHTML('beforeend', '<p>Sponsored banner from the ad script.</p>'));"
)
AD_FRAME = b"<p>Sponsored frame content from the ad server.</p>"
# A site that withholds its article when its ad script fails to load.
WALLED = """<!doctype html><html lang="en"><head><title>Tide tables</title></head><body><main>
<h1>Tide tables</h1><p>High water at the harbour mouth comes fifty minutes later each day,
and spring tides follow the new and the full moon by about two days.</p></main>
<script src="http://{script}:{port}/ad/gpt.js" onerror="document.querySelector('main')
.innerHTML='<h2>Please allow ads on our site</h2><p>Looks like you are using an ad blocker.'
+ ' Please turn off your ad blocker and refresh the page.</p>'"></script></body></html>"""


@pytest.fixture
def ad_site() -> Iterator[tuple[int, list[tuple[str, str]]]]:
    hits: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            hits.append((self.headers.get("Host", "").split(":")[0], path))
            port = self.server.server_port
            if path == "/ad/gpt.js":
                body, kind = AD_SCRIPT, "application/javascript"
            elif path == "/ad/frame":
                body, kind = AD_FRAME, "text/html"
            elif path == "/walled":
                body = WALLED.format(script=SCRIPT_HOST, port=port).encode()
                kind = "text/html; charset=utf-8"
            else:
                body = ARTICLE.format(script=SCRIPT_HOST, frame=FRAME_HOST, port=port).encode()
                kind = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port, hits
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture(autouse=True)
def listed_names_reach_the_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chrome resolves the two listed names to the fixture server (both launch paths)."""
    assert listed(SCRIPT_HOST, listed_hosts()) and listed(FRAME_HOST, listed_hosts())
    original = browser._routing_args
    rule = f"--host-resolver-rules=MAP {SCRIPT_HOST} 127.0.0.1, MAP {FRAME_HOST} 127.0.0.1"
    monkeypatch.setattr(browser, "_routing_args", lambda proxied: [*original(proxied), rule])


async def _read(url: str, *, enabled: bool) -> tuple[str, dict[str, str], str]:
    settings = Settings(ad_blocking={"enabled": enabled}, http_first={"enabled": False})
    async with Engine(settings, cache=NullCache()) as engine:
        doc = await engine.scrape(url, ScrapeOptions(timeout_s=20))
    assert doc.status == "ok", doc.error
    return doc.markdown, doc.meta, doc.tier


async def test_listed_hosts_never_reach_the_server_and_the_article_reads(
    ad_site: tuple[int, list[tuple[str, str]]],
) -> None:
    port, hits = ad_site
    markdown, meta, tier = await _read(f"http://127.0.0.1:{port}/article", enabled=True)
    assert tier == "browser"
    assert "the tugs take their lines once the bow passes the breakwater" in markdown
    assert "Sponsored" not in markdown
    assert [path for _, path in hits] == ["/article"]
    assert meta["blocked_requests"] == "2"


async def test_with_the_switch_off_the_same_requests_arrive(
    ad_site: tuple[int, list[tuple[str, str]]],
) -> None:
    port, hits = ad_site
    markdown, meta, _ = await _read(f"http://127.0.0.1:{port}/article", enabled=False)
    assert "the tugs take their lines once the bow passes the breakwater" in markdown
    assert (SCRIPT_HOST, "/ad/gpt.js") in hits
    assert (FRAME_HOST, "/ad/frame") in hits
    assert "blocked_requests" not in meta


async def test_a_page_on_a_listed_site_is_read_with_that_sites_own_hosts(
    ad_site: tuple[int, list[tuple[str, str]]],
) -> None:
    port, hits = ad_site
    markdown, meta, _ = await _read(f"http://{FRAME_HOST}:{port}/article", enabled=True)
    assert "The harbour master opens the lock gates" in markdown
    # An ad company's own page: its own site's frame is its content; another listed site's
    # script is still refused.
    assert sorted(hits) == [(FRAME_HOST, "/ad/frame"), (FRAME_HOST, "/article")]
    assert "Sponsored frame content" in markdown and "Sponsored banner" not in markdown
    assert meta["blocked_requests"] == "1"


async def test_a_page_that_withholds_its_text_without_ads_is_read_again_with_them(
    ad_site: tuple[int, list[tuple[str, str]]],
) -> None:
    port, hits = ad_site
    markdown, meta, _ = await _read(f"http://127.0.0.1:{port}/walled", enabled=True)
    assert "spring tides follow the new and the full moon" in markdown
    assert "ad blocker" not in markdown
    assert meta["ad_block_notice"] == "read again with ads"
    assert "blocked_requests" not in meta
    # The first reading refused the script; the second loaded it.
    assert [path for _, path in hits] == ["/walled", "/walled", "/ad/gpt.js"]
