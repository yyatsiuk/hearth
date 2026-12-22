import re

import pytest

from conftest import PAGES
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("end", [18, 0], ids=["finishes", "exceeds-budget"])
async def test_rewritten_number(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, end: int
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/meter",
        """<main><h1>Inventory report</h1><p>Sealed cartons:
        <span aria-label="Sealed cartons" id="meter">7000</span></p>
        <p>The warehouse updates the meter as the cartons pass the loading bay.</p></main>
        <script>let tick = 0; const timer = setInterval(() => {
          meter.textContent = String(7000 + ++tick);
          if (tick === END) clearInterval(timer);
        }, 40);</script>""".replace("END", str(end)),
    )
    async with Engine(Settings(settle=SettleSettings(max_s=1.8))) as engine:
        doc = await engine.scrape(fixture_server + "/meter")
    assert doc.ok, doc.error
    if end:
        assert "7018" in doc.markdown
        assert not any("changing" in w for w in doc.diagnostics.warnings)
    else:
        assert "value still changing" in doc.markdown and "70" not in doc.markdown
        assert any("Sealed cartons" in w and "changing" in w for w in doc.diagnostics.warnings)
        assert doc.diagnostics.settle_ms is not None and doc.diagnostics.settle_ms < 2300


@pytest.mark.parametrize("distance", [1200, 50_000], ids=["visited", "out-of-reach"])
async def test_scroll_counter(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, distance: int
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/cargo",
        """<main><h1>Ship arrivals</h1>
        <p>The manifest lists all of the scheduled arrivals for the next survey.</p>
        <p>Damaged cartons: <b>0</b></p><div style="height:DISTANCEpx"></div>
        <h2 aria-label="Ships unloaded" data-count-on-scroll id="ships">0</h2></main>
        <script>const watch = new IntersectionObserver(entries => {
          if (!entries.some(e => e.isIntersecting)) return;
          watch.disconnect();
          let n = 0; const timer = setInterval(() => {
            ships.firstChild.data = String(++n);
            if (n === 16) clearInterval(timer)
          }, 45);
        });
        watch.observe(ships)</script>""".replace("DISTANCE", str(distance)),
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/cargo")
    assert doc.ok, doc.error
    assert "Damaged cartons: **0**" in doc.markdown
    if distance == 1200:
        assert "## 16" in doc.markdown
    else:
        assert "## 0" not in doc.markdown
        assert any("Ships unloaded" in w for w in doc.diagnostics.warnings)


@pytest.mark.parametrize("loads", [True, False], ids=["late-data", "unfilled"])
async def test_declared_counter_waits_for_its_first_rewrite(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, loads: bool
) -> None:
    # A widget script is installed, its number is initialized to zero, and the page
    # loads completely before the app starts animating the value from a data request.
    html = """<title>Harbour balance</title><script nomodule src="/vendor/countup.min.js"></script>
        <main><h1>Harbour balance</h1><p>Crates remaining:</p>
        <h2 id="balanceCounter" aria-label="Crates remaining">0</h2>
        <h3 id="reported-errors">0</h3><p>Vessels lost: <span data-counter>0</span></p>
        <p>The report covers the last shipment reaching the south pier.</p></main>"""
    if loads:
        html += """<script>setTimeout(() => {
            let n=0; const t=setInterval(() => {
                balanceCounter.textContent=String(++n);
                if(n===14) clearInterval(t);
            }, 40);
        }, 650)</script>"""
    monkeypatch.setitem(PAGES, "/deferred-number", html)
    async with Engine(Settings(settle=SettleSettings(max_s=2.1))) as engine:
        doc = await engine.scrape(fixture_server + "/deferred-number")
    assert doc.ok
    assert "Vessels lost: 0" in doc.markdown and "### 0" in doc.markdown
    if loads:
        assert "## 14" in doc.markdown
        assert not any("Crates remaining" in w for w in doc.diagnostics.warnings)
    else:
        assert "## 0" not in doc.markdown.splitlines()
        assert any("Crates remaining" in w for w in doc.diagnostics.warnings)


@pytest.mark.parametrize("full", [False, True], ids=["article", "full-page"])
async def test_side_meter_only_holds_a_read_that_includes_it(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, full: bool
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/side",
        """<main><h1>Warehouse inventory</h1>
        <p>The survey counted every carton in both buildings after the shift ended.</p>
        <p>Damaged parcels: <b data-count-to="0">0</b></p></main>
        <aside>Clock: <b id="sideClock">73100</b></aside><script>
        let n=73100;setInterval(()=>sideClock.textContent=++n,30)</script>""",
    )
    async with Engine(Settings(settle=SettleSettings(max_s=1.2))) as engine:
        doc = await engine.scrape(
            fixture_server + "/side", ScrapeOptions(mode="full" if full else "main")
        )
    assert doc.ok and doc.diagnostics.settle_ms is not None
    assert "Damaged parcels: **0**" in doc.markdown
    if full:
        assert "still changing" in doc.markdown
        assert any("Clock" in w for w in doc.diagnostics.warnings)
    else:
        assert "Clock" not in doc.markdown
        assert not any("changing" in w for w in doc.diagnostics.warnings)
        assert doc.diagnostics.settle_ms < 1000


async def test_many_changing_numbers_withhold_every_value(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fields = "".join(f"<p>Dock {i}: <b>73100</b></p>" for i in range(43))
    monkeypatch.setitem(
        PAGES,
        "/many",
        f"""<main><h1>Dock counters</h1>
        <p>Daily capacity: <em>258</em></p>{fields}</main>
        <script>let n=73100;setInterval(()=>{{ n++;
        document.querySelectorAll('b').forEach(el=>el.textContent=n)}},35);</script>""",
    )
    async with Engine(Settings(settle=SettleSettings(max_s=0.7, scroll_max_s=0.5))) as engine:
        doc = await engine.scrape(fixture_server + "/many")
    assert doc.ok
    assert doc.markdown.count("still changing") == 43
    assert "258" in doc.markdown
    assert any("43" in w for w in doc.diagnostics.warnings)


async def test_unmarked_scroll_meter_keeps_the_value_seen_before_its_reset(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/reset",
        """<main><h1>Turnstile report</h1>
    <p>The report records passenger totals at the final gate.</p><div style="height:1800px"></div>
    <p>Arrivals: <b id="stat">0</b></p></main><script>
    let t, n=0; new IntersectionObserver(es => {
      clearInterval(t);
      if (!es[0].isIntersecting) {stat.textContent='0'; return}
      t=setInterval(()=>{stat.textContent=++n;if(n===16)clearInterval(t)},20)
    }).observe(stat)</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/reset")
    assert doc.ok and "Arrivals: **16**" in doc.markdown


async def test_an_animated_page_redraws_no_faster_than_a_screen_shows(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without a frame limit one small animation drew 18,000 frames a second on three cores.
    monkeypatch.setitem(
        PAGES,
        "/turntable",
        """<style>@keyframes turn {to {transform: rotate(360deg)}}
        #plate {width: 40px; height: 40px; background: teal; animation: turn 1s linear infinite}
        </style><main><h1>Turntable report</h1><div id="plate"></div>
        <p>The plate turns while the workshop log is open on the bench.</p>
        <p id="log">Loading...</p></main>
        <script>let frames = 0; const start = performance.now();
        const draw = () => {
          frames++;
          const seconds = (performance.now() - start) / 1000;
          if (seconds < 0.5) return requestAnimationFrame(draw);
          log.textContent = `The bench counted ${Math.round(frames / seconds)} frames a second.`;
        };
        requestAnimationFrame(draw);</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/turntable")
    assert doc.ok, doc.error
    counted = re.search(r"counted (\d+) frames a second", doc.markdown)
    assert counted and int(counted[1]) <= 500  # the fastest screens show 480 to 500
