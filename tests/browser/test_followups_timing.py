from statistics import median

import pytest
from tests.support.platform import SLOW_MACHINE

from conftest import PAGES
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


async def test_static_page_phases_are_measured_and_scroll_has_no_fixed_delays(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paragraphs = "".join(f"<p>Paragraph {i} " + "useful content " * 20 + "</p>" for i in range(100))
    monkeypatch.setitem(
        PAGES, "/static-long", "<title>Static long</title><main>" + paragraphs + "</main>"
    )
    timings = []
    async with Engine() as engine:
        # The daemon keeps Chrome warm; exclude its one-time launch from this measurement.
        await engine.scrape(fixture_server + "/article", ScrapeOptions(fresh=True))
        for _ in range(3):
            doc = await engine.scrape(fixture_server + "/static-long", ScrapeOptions(fresh=True))
            assert doc.ok, doc.error
            assert "Paragraph 0" in doc.markdown and "Paragraph 99" in doc.markdown
            phases = doc.diagnostics.model_dump()
            names = ("navigation_ms", "settle_ms", "scroll_ms", "snapshot_ms", "extraction_ms")
            assert all(isinstance(phases.get(name), int) for name in names), phases
            assert all(phases[name] >= 0 for name in names)
            assert sum(phases[name] for name in names) <= doc.diagnostics.total_ms + 5
            timings.append(doc.diagnostics)
    assert median(d.total_ms for d in timings) < 2500
    assert median(d.scroll_ms for d in timings) < 1000


@pytest.mark.parametrize("transform", ["none", "translateX(100vw)", "translateY(100vh)"])
async def test_delayed_scroll_reveal_is_retained_before_leaving_its_viewport(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
    transform: str,
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/delayed-reveal",
        """<title>Delayed reveal</title>
    <main style="height:6000px"><h1>Visible story</h1>
    <section id="story" style="position:absolute;top:1000px;opacity:0;transform:TRANSFORM"><p>
    The delayed story becomes visible during scrolling, then hides again on return to the top.
    It must remain readable because the browser observed it during the scroll pass.</p></section>
    </main><script>let timer; addEventListener('scroll', () => {
      clearTimeout(timer); const story = document.querySelector('#story');
      if (scrollY > 500 && scrollY < 2000) {
        timer = setTimeout(() => { story.style.opacity='1'; story.style.transform='none'; }, 80);
      } else { story.style.opacity='0'; story.style.transform='TRANSFORM'; }
    });</script>""".replace("TRANSFORM", transform),
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/delayed-reveal")
    assert doc.ok, doc.error
    assert "The delayed story becomes visible" in doc.markdown


async def test_offscreen_hidden_panels_do_not_add_scroll_delays(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden = '<div style="position:absolute;top:0;opacity:0">' + "Menu text " * 60 + "</div>"
    content = "<p>Readable article paragraph.</p>" * 100
    monkeypatch.setitem(
        PAGES, "/hidden-menu", hidden + '<main style="height:20000px">' + content + "</main>"
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/hidden-menu")
    assert doc.ok and "Readable article" in doc.markdown
    assert "Menu text" not in doc.markdown
    assert doc.diagnostics.scroll_ms is not None and doc.diagnostics.scroll_ms < 1000 * SLOW_MACHINE


async def test_hidden_navigation_does_not_add_scroll_delays(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden = '<nav style="position:fixed;top:0;opacity:0">' + "Menu text " * 60 + "</nav>"
    content = "<p>Readable article paragraph.</p>" * 100
    monkeypatch.setitem(
        PAGES, "/fixed-menu", hidden + '<main style="height:20000px">' + content + "</main>"
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/fixed-menu")
    assert doc.ok and "Readable article" in doc.markdown
    assert "Menu text" not in doc.markdown
    assert doc.diagnostics.scroll_ms is not None and doc.diagnostics.scroll_ms < 1000 * SLOW_MACHINE


@pytest.mark.parametrize("tag", ["nav", "footer"])
async def test_full_mode_retains_delayed_navigation_content(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, tag: str
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/full-reveal",
        """<main style="height:6000px"><h1>Visible story</h1>
        <TAG id="story" style="position:absolute;top:1000px;opacity:0">
        The navigation explanation is explicitly requested in full mode. Its useful text must
        survive returning to the top after the browser actually observed it while scrolling.
        </TAG></main><script>let timer; addEventListener('scroll', () => {
          clearTimeout(timer); const story = document.querySelector('#story');
          if (scrollY > 500 && scrollY < 2000) {
            timer = setTimeout(() => { story.style.opacity='1'; }, 80);
          } else { story.style.opacity='0'; }
        });</script>""".replace("TAG", tag),
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/full-reveal", ScrapeOptions(mode="full"))
    assert doc.ok and "navigation explanation is explicitly requested" in doc.markdown


async def test_delayed_lazy_code_is_loaded_before_leaving_its_viewport(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/lazy-code",
        """<main style="height:6000px"><h1>Code tutorial</h1>
        <pre id="code" style="position:absolute;top:1000px">~</pre></main>
        <script>let timer; addEventListener('scroll', () => {
          clearTimeout(timer);
          if (scrollY > 500 && scrollY < 2000) {
            timer = setTimeout(() => {
              document.querySelector('#code').textContent = 'curl https://example-forum.com/data';
            }, 80);
          }
        });</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/lazy-code")
    assert doc.ok and "curl https://example-forum.com/data" in doc.markdown


async def test_scroll_waits_for_an_incomplete_code_editor(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/pending-code",
        """<main style="height:6000px"><h1>Code tutorial</h1>
        <pre id="code" style="position:absolute;top:1000px">~</pre></main>
        <script>addEventListener('scroll', () => {
          setTimeout(() => {
            document.querySelector('#code').textContent = 'curl https://example-forum.com/data';
          }, 1000);
        }, {once:true});</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/pending-code")
    assert doc.ok and "curl https://example-forum.com/data" in doc.markdown
