from pathlib import Path

import pytest
from tests.support.platform import SLOW_MACHINE

from conftest import BUTTON_CHECK, PAGES, FixtureHandler
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("restore", [True, False], ids=["restored", "empty"])
async def test_page_without_a_document_element(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, restore: bool
) -> None:
    restore_root = "setTimeout(() => document.append(root), 500);" if restore else ""
    monkeypatch.setitem(
        PAGES,
        "/rootless",
        """<!doctype html><title>Field guide</title><main><h1>Field guide</h1>
        <p>The north bank walk starts at the footbridge and follows the river upstream.</p>
        </main><script>addEventListener('DOMContentLoaded', () => {
            const root = document.documentElement;
            root.remove();
        """
        + restore_root
        + "});</script>",
    )
    async with Engine(Settings(settle=SettleSettings(max_s=1.5))) as engine:
        doc = await engine.scrape(fixture_server + "/rootless")
    if restore:
        assert doc.ok and "north bank walk" in doc.markdown, doc.block
    else:
        assert doc.status == "error" and doc.block and doc.block.kind == "not_rendered", doc.block


async def test_smooth_scroll_visits_each_viewport_for_lazy_content(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/smooth-lazy",
        """<style>html {scroll-behavior: smooth}</style>
        <main><h1>Guide</h1><p>The introduction is already available.</p>
        <div style="height: 6000px"></div><section id="chapter" style="height: 800px">
        <h2>Lazy chapter</h2></section></main><script>
        const chapter = document.querySelector('#chapter');
        new IntersectionObserver(entries => {
          if (entries.some(entry => entry.isIntersecting)) {
            const p = document.createElement('p');
            p.textContent = 'The viewport loaded this distant chapter.';
            chapter.appendChild(p);
          }
        }).observe(chapter);
        </script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/smooth-lazy")
    assert doc.ok, doc.error
    assert "The viewport loaded this distant chapter." in doc.markdown


async def test_final_viewport_can_append_text_after_earlier_scroll_growth(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/scroll-late-timer",
        """<main><h1>Scroll guide</h1><p>The introduction is already present.</p>
        <div style="height:6000px"></div>
        <div style="opacity:0;transform:translateX(1px)">
        This hidden reveal candidate keeps the reader waiting at each viewport long enough
        for earlier growth to settle before the final viewport is reached.
        </div></main><script>
        let early = false, final = false;
        addEventListener('scroll', () => {
          if (!early) {
            early = true;
            const p = document.createElement('p');
            p.textContent = 'Early scroll content.';
            document.querySelector('main').append(p);
          }
          if (!final && scrollY + innerHeight >= document.documentElement.scrollHeight) {
            final = true;
            setTimeout(() => {
              const p = document.createElement('p');
              p.textContent = 'The final viewport loaded its delayed passage.';
              document.querySelector('main').append(p);
            }, 400);
          }
        });</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/scroll-late-timer")
    assert doc.ok, doc.error
    assert "Early scroll content." in doc.markdown
    assert "The final viewport loaded its delayed passage." in doc.markdown


@pytest.mark.parametrize("delay_ms", [300, 800, 1200])
async def test_delayed_lazy_sections_are_complete(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, delay_ms: int
) -> None:
    fixture = Path(__file__).parent / "fixtures" / "lazy-sections.html"
    monkeypatch.setitem(PAGES, "/lazy-sections", fixture.read_text(encoding="utf-8"))
    async with Engine() as engine:
        doc = await engine.scrape(f"{fixture_server}/lazy-sections?delay={delay_ms}")
    assert doc.ok, doc.error
    chapters = [i for i in range(1, 7) if f"DELAYEDCHAPTER{i}" in doc.markdown]
    assert chapters == list(range(1, 7)), (delay_ms, chapters, len(doc.markdown.split()))
    assert all(f"chapter{i}word59" in doc.markdown for i in range(1, 7))
    assert len(doc.markdown.split()) >= 408


@pytest.mark.parametrize("delay_ms", [1200, 5000], ids=["loads", "bounded"])
async def test_scroll_waits_for_inflight_content_within_its_budget(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, delay_ms: int
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/network-lazy",
        """<main style="min-height:6000px"><h1>Network field guide</h1>
        <p>The introduction is already readable and the final chapter follows.</p>
        <p>LONG_ENOUGH</p></main>
        <script>addEventListener('scroll', async () => {
          const response = await fetch('/lazy-data?delay=DELAY');
          const paragraph = document.createElement('p');
          paragraph.textContent = await response.text();
          document.querySelector('main').append(paragraph);
        }, {once:true});</script>""".replace("DELAY", str(delay_ms))
        # A page of fewer than 50 words waits for its own data beyond the scroll (late_text.py).
        .replace("LONG_ENOUGH", "Each station keeps its own log of the day. " * 6),
    )
    async with Engine(Settings(settle=SettleSettings(scroll_max_s=2.5))) as engine:
        doc = await engine.scrape(fixture_server + "/network-lazy")
    assert doc.ok, doc.error
    assert doc.diagnostics.scroll_ms is not None
    if delay_ms == 1200:
        assert "scroll-triggered request supplied the final chapter" in doc.markdown
        assert 1800 <= doc.diagnostics.scroll_ms < 2800
    else:
        assert "scroll-triggered request supplied" not in doc.markdown
        assert 2400 <= doc.diagnostics.scroll_ms < 2800


async def test_scroll_does_not_wait_for_speculative_navigation_prefetch(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/speculative-prefetch",
        """<main style="min-height:4000px"><h1>Complete static guide</h1>
        <p>All article content is present before scrolling starts.</p></main>
        <script>addEventListener('scroll', () => {
          fetch('/lazy-data?delay=5000', {headers:{'Next-Router-Prefetch':'1'}});
        }, {once:true});</script>""",
    )
    requests_before = FixtureHandler.hits.count("/lazy-data")
    async with Engine(Settings(settle=SettleSettings(scroll_max_s=2.5))) as engine:
        doc = await engine.scrape(fixture_server + "/speculative-prefetch")
    assert doc.ok and "All article content is present" in doc.markdown
    assert FixtureHandler.hits.count("/lazy-data") > requests_before
    assert doc.diagnostics.scroll_ms is not None
    assert doc.diagnostics.scroll_ms < 1000 * SLOW_MACHINE, doc.diagnostics


async def test_scroll_waits_for_a_response_callback_to_render(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/response-callback",
        """<main style="min-height:4000px"><h1>Field guide</h1>
        <p>The introduction precedes the delayed chapter.</p></main>
        <script>addEventListener('scroll', async () => {
          const response = await fetch('/lazy-data?delay=600');
          const text = await response.text();
          setTimeout(() => {
            const paragraph = document.createElement('p');
            paragraph.textContent = text;
            document.querySelector('main').append(paragraph);
          }, 400);
        }, {once:true});</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/response-callback")
    assert doc.ok, doc.error
    assert "scroll-triggered request supplied the final chapter" in doc.markdown


@pytest.mark.parametrize("pre_content", ["", " \n\t "])
async def test_empty_pre_does_not_wait_for_a_code_editor(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, pre_content: str
) -> None:
    paragraphs = "".join(f"<p>Paragraph {i}: " + "Readable text. " * 20 + "</p>" for i in range(60))
    monkeypatch.setitem(
        PAGES,
        "/empty-pre",
        f"<main><h1>Finished article</h1><pre>{pre_content}</pre>{paragraphs}</main>",
    )
    async with Engine() as engine:
        await engine.scrape(fixture_server + "/article", ScrapeOptions(fresh=True))
        doc = await engine.scrape(fixture_server + "/empty-pre", ScrapeOptions(fresh=True))
    assert doc.ok and "Paragraph 59" in doc.markdown
    assert doc.diagnostics.scroll_ms is not None
    assert doc.diagnostics.scroll_ms < 1000 * SLOW_MACHINE, doc.diagnostics


@pytest.mark.parametrize(
    ("tag", "scroll_max_s"), [("section", 4.0), ("section", 0.4), ("div", 4.0)]
)
async def test_decorative_empty_section_does_not_consume_scroll_budget(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, tag: str, scroll_max_s: float
) -> None:
    paragraphs = (
        "<p>Completed static article content with no loading code. " + "words " * 40 + "</p>"
    ) * 40
    monkeypatch.setitem(
        PAGES,
        "/decorative-cover",
        '<main><h1>Complete article</h1><TAG style="height:1200px;background:#ddd" '
        'aria-label="Decorative cover"></TAG>'.replace("TAG", tag)
        + paragraphs
        + "</main>",
    )
    async with Engine(Settings(settle=SettleSettings(scroll_max_s=scroll_max_s))) as engine:
        await engine.scrape(fixture_server + "/article", ScrapeOptions(fresh=True))
        doc = await engine.scrape(fixture_server + "/decorative-cover", ScrapeOptions(fresh=True))
    assert doc.ok, doc.error
    assert doc.markdown.count("Completed static article content") == 40
    assert doc.markdown.count("words") == 1600
    assert doc.diagnostics.scroll_ms is not None
    assert doc.diagnostics.scroll_ms < min(1800 * SLOW_MACHINE, scroll_max_s * 1000 + 200), (
        doc.diagnostics
    )
    assert doc.diagnostics.total_ms < 2500 * SLOW_MACHINE, doc.diagnostics


async def test_visible_visitor_check_while_deferred_script_holds_domcontentloaded(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/slow-check",
        BUTTON_CHECK.replace("the button below", "here")
        + '<script defer src="/lazy-data?delay=12000"></script>',
    )
    async with Engine() as engine:
        doc = await engine.scrape(
            fixture_server + "/slow-check",
            ScrapeOptions(timeout_s=8, browser_recovery=False, fallback=False),
        )
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic", doc.error
    suggestion = "hearth unlock" if engine.unlock_available else "open it in your own browser"
    assert doc.stats.words == 0 and suggestion in doc.block.suggestion
    assert doc.diagnostics.total_ms < 7500


async def test_continue_form_on_a_loading_page_waits_for_its_real_content(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/slow-notice",
        "<title>Fixture store</title><main><h2>Press here to continue.</h2>"
        '<form action="/next"><button>Continue</button></form></main>'
        '<script defer src="/lazy-data?delay=3500"></script>'
        '<script>document.addEventListener("DOMContentLoaded", () => {'
        'document.querySelector("main").innerHTML = "<h1>Desk lamp</h1><p>Brass shade.</p>";'
        "});</script>",
    )
    async with Engine() as engine:
        doc = await engine.scrape(
            fixture_server + "/slow-notice",
            ScrapeOptions(timeout_s=12, browser_recovery=False, fallback=False),
        )
    assert doc.ok and "Brass shade." in doc.markdown


async def test_empty_article_waits_for_its_inflight_data(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/revision",
        """<main><aside>Earlier revisions</aside><div>Edition 4</div>
        <article><div>Act 61<h1>Waterways Act</h1></div><div></div></article></main><script>
        fetch('/lazy-data?delay=1200').then(r => r.text()).then(t => {
            document.querySelector('article').textContent = t;
        });</script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/revision")
    assert doc.ok and "supplied the final chapter" in doc.markdown


async def test_reader_scroll_uses_browser_functions(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/custom-scroll",
        """<!doctype html><main><h1>Reference</h1><div style="height:5000px"></div></main>
        <script>
        window.scrollTo = window.scrollBy = function(section) { section.offset(); };
        addEventListener('scroll', () => {
            if (scrollY && !document.querySelector('p')) {
                const p = document.createElement('p');
                p.textContent = 'This section appeared after scrolling.';
                document.querySelector('main').appendChild(p);
            }
        });
        </script>""",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/custom-scroll")
    assert doc.ok and "This section appeared after scrolling." in doc.markdown, doc.block


async def test_blank_page_reports_its_own_script_error(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/broken-reference",
        "<title>Reference</title><main></main><script>throw Error('Index failed to load')</script>",
    )
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/broken-reference")
    assert doc.status == "error" and doc.block
    assert "Page script: Index failed to load" in doc.block.evidence
