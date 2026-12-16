"""The public reader handles app shells and timeouts on the local fixture server."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.support.platform import SLOW_MACHINE

from conftest import PAGES
from hearth.config import Settings
from hearth.daemon.batch import batch_scrape
from hearth.egress import tunnel
from hearth.engine.router import Engine
from hearth.models import ScrapeOptions
from hearth.tools.requests import BatchRequest

pytestmark = pytest.mark.browser


async def test_fragment_results_wait_for_the_open_data_request(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/regional-totals",
        """<title>Regional totals</title><main><h1>Regional totals</h1>
        <p>The selected district lists its quarterly readings in source order.</p>
        <div id="results">No survey records available</div></main>
        <script>
        if (location.hash === '#north') {
          fetch('/lazy-data?delay=1600').then(r => r.text()).then(value => {
            document.getElementById('results').innerHTML =
              '<table><tr><th>District</th><th>Note</th></tr>'
              + '<tr><td>North</td><td>' + value + '</td></tr></table>';
          });
        }
        </script>""",
    )
    settings = Settings(settle={"max_s": 3}, http_first={"enabled": False})
    async with Engine(settings, passes=None) as engine:
        doc = await engine.scrape(
            fixture_server + "/regional-totals#north",
            ScrapeOptions(fresh=True, fallback=False, timeout_s=8),
        )
    assert (
        doc.ok
        and "| North | The scroll-triggered request supplied the final chapter. |" in doc.markdown
    )


@pytest.fixture
def app_routes(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setitem(
        PAGES,
        "/app-results",
        """<title>Hotels</title><main><h1>Hotels</h1>
        <ul aria-label="Search results" aria-live="polite" style="min-height: 30px"></ul>
        </main><script>
        setTimeout(() => {
          document.querySelector('ul').innerHTML = [
            ['Bay Lodge', 110], ['Hill Hotel', 80], ['Dale Inn', 70]
          ].map(([name, price]) => '<li><h2><a href="/' + name.split(' ')[0]
            + '">' + name + '</a></h2><p>$' + price + '</p></li>').join('');
        }, 1100);
        </script>""",
    )
    monkeypatch.setitem(
        PAGES,
        "/app-shell",
        """<title>Cabins</title><main><h1>Cabins</h1>
        <ul aria-label="Search results" aria-live="polite" style="min-height: 30px"></ul>
        </main>""",
    )
    yield


@pytest.mark.usefixtures("app_routes")
async def test_waits_for_a_named_live_list_and_marks_one_that_stays_empty(
    fixture_server: str,
) -> None:
    settings = Settings(settle={"max_s": 2}, http_first={"enabled": False})
    options = ScrapeOptions(fresh=True, fallback=False, timeout_s=8)
    async with Engine(settings, passes=None) as engine:
        loaded = await engine.scrape(fixture_server + "/app-results", options)
        empty = await engine.scrape(fixture_server + "/app-shell", options)
    assert loaded.ok and "- [Bay Lodge]" in loaded.markdown and "$110" in loaded.markdown
    assert not any(w.startswith("incomplete:") for w in loaded.diagnostics.warnings)
    assert empty.status == "error" and empty.block and empty.block.kind == "not_rendered"
    assert empty.diagnostics.warnings[0] == "incomplete: the list has not loaded"


async def test_browser_reports_direct_relay_refusal_and_preserves_origin_http_status(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect = tunnel._connect

    async def refuse_one(route, ip, port):
        if port == 40123:
            raise ConnectionResetError()
        return await connect(route, ip, port)

    monkeypatch.setattr(tunnel, "_connect", refuse_one)
    settings = Settings(
        egress={"unused": {"proxy": "http://127.0.0.1:2"}},
        recovery={"open_copy": False, "archive": False},
        http_first={"enabled": False},
    )
    options = ScrapeOptions(fresh=True, fallback=False, timeout_s=8)
    async with Engine(settings, passes=None) as engine:
        reset = await engine.scrape("http://127.0.0.1:40123/synthetic", options)
        denied = await engine.scrape(fixture_server + "/empty/403", options)
    assert reset.status == "blocked" and reset.block and reset.block.kind == "connection_reset", (
        reset
    )
    assert denied.status == "blocked" and denied.http_status == 403, denied


async def test_timeout_then_three_healthy_batch_reads(
    fixture_server: str,
    tmp_path: Path,
) -> None:
    settings = Settings(
        http_first={"enabled": False},
        recovery={"open_copy": False, "archive": False},
        browser_recovery={"enabled": False},
    )
    options = ScrapeOptions(fresh=True, fallback=False, timeout_s=2 * SLOW_MACHINE)
    request = BatchRequest(
        urls=(fixture_server + "/busy", *(f"{fixture_server}/article?i={i}" for i in range(4))),
        cwd=str(tmp_path),
        options=options,
    )
    async with Engine(settings, passes=None) as engine:
        assert (await engine.scrape(fixture_server + "/article")).ok
        timed = await batch_scrape(engine, request, settings)
        retried = await batch_scrape(
            engine, request.model_copy(update={"urls": request.urls[1:4]}), settings
        )
    assert timed[0].block and timed[0].block.kind == "timeout"
    assert all(doc.ok for doc in timed[1:])
    assert all(doc.ok for doc in retried)
