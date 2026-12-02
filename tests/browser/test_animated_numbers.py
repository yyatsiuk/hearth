import pytest

from conftest import PAGES
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine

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
