"""Local feeds that stop, leave a load pending, or grow outside the reading."""

import pytest
from tests.support.platform import SLOW_MACHINE

from conftest import PAGES
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser


async def read(
    server: str,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    *,
    steps: int = 3,
    seconds: float = 4,
    settle_s: float = 8,
) -> Document:
    # These pages already have a full reading. Short shells with a loader get a separate wait.
    intro = "<p>" + "Each entry records the sample date, location and conditions. " * 10 + "</p>"
    monkeypatch.setitem(PAGES, "/observations", body.replace("</h1>", "</h1>" + intro, 1))
    settings = SettleSettings(scroll_max_steps=steps, scroll_max_s=seconds, max_s=settle_s)
    options = ScrapeOptions(fallback=False, timeout_s=min(120, 30 * SLOW_MACHINE))
    async with Engine(Settings(settle=settings)) as engine:
        doc = await engine.scrape(server + "/observations", options)
    assert doc.ok, doc.error
    return doc


def notices(doc: Document) -> list[str]:
    return [w for w in doc.diagnostics.warnings if w.startswith("incomplete:")]


@pytest.mark.parametrize("scrollable", [True, False], ids=["waiting-at-bottom", "no-scroll"])
async def test_timer_with_a_trailing_list_marker(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, scrollable: bool
) -> None:
    body = """<main><h1>Survey results</h1><ol><li>First sample</li><li>Second sample</li></ol>
        <div><span>Loading...</span></div></main><script>addEventListener('scroll', () => {
            setTimeout(() => document.querySelector('ol').insertAdjacentHTML('beforeend',
                '<li>Third sample</li>'), 2000);
        }, {once:true});</script>"""
    if scrollable:
        body = "<style>li {height:65vh}</style>" + body
    doc = await read(fixture_server, monkeypatch, body)
    assert "Second sample" in doc.markdown and "Third sample" not in doc.markdown
    scroll_warnings = [w for w in notices(doc) if "scroll limit" in w]
    if scrollable:
        assert len(scroll_warnings) == 1 and "2 items observed" in scroll_warnings[0]
    else:
        assert doc.diagnostics.scroll_ms == 0 and not scroll_warnings


@pytest.mark.parametrize("follow", [False, True], ids=["bottom-before-append", "bottom-after-cap"])
async def test_a_final_batch_delivered_during_the_quiet_wait_is_complete(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, follow: bool
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Complete results</h1><ol style="line-height:120vh">
        <li>First sample</li><li>Second sample</li></ol><div id="tail">Loading...</div></main>
        <script>addEventListener('scroll', async () => {
            await fetch('/lazy-data?delay=300');
            document.querySelector('ol').insertAdjacentHTML('beforeend', '<li>Final sample</li>');
            document.querySelector('#tail').remove();
            FOLLOW
        }, {once:true});</script>""".replace(
            "FOLLOW", "scrollTo(0, document.documentElement.scrollHeight);" if follow else ""
        ),
        steps=1 if follow else 3,
    )
    assert "Final sample" in doc.markdown
    assert not notices(doc)


@pytest.mark.parametrize("earlier_batch", [False, True], ids=["first-load", "next-load"])
async def test_pending_data_at_the_list_end(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, earlier_batch: bool
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Survey</h1><ol style="line-height:55vh">
        <li>First sample</li><li>Second sample</li></ol></main>
        <script>addEventListener('scroll', async () => {
            const list = document.querySelector('ol');
            if (APPEND) list.insertAdjacentHTML('beforeend', '<li>Third sample</li>');
            else list.setAttribute('aria-busy', 'true');
            await fetch('/lazy-data?delay=1800');
            list.insertAdjacentHTML('beforeend', '<li>Fourth sample</li>');
        }, {once:true});</script>""".replace("APPEND", str(earlier_batch).lower()),
        seconds=0.5,
    )
    assert ("Third sample" in doc.markdown) is earlier_batch
    assert "Fourth sample" not in doc.markdown
    count = 3 if earlier_batch else 2
    assert any(f"{count} items observed" in w for w in notices(doc))


@pytest.mark.parametrize(
    "region",
    [
        "header",
        "nav",
        "footer",
        "aside",
        'div role="complementary"',
        "dialog open",
        'div role="dialog"',
    ],
)
async def test_growth_in_page_furniture_never_counts(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, region: str
) -> None:
    tag = region.partition(" ")[0]
    doc = await read(
        fixture_server,
        monkeypatch,
        """<style>dialog {position:static}</style><main><h1>Complete field guide</h1>
        <p style="height:105vh">The full account is already here.</p>
        <REGION><ol><li>First link</li><li>Second link</li></ol><div>Loading...</div></CLOSE>
        </main><script>addEventListener('scroll', () => {
            document.querySelector('ol').insertAdjacentHTML('beforeend',
                '<li style="height:45vh">New link</li>');
        }, {once:true});</script>""".replace("REGION", region).replace("CLOSE", tag),
        steps=1,
    )
    assert "full account" in doc.markdown and not notices(doc)


@pytest.mark.parametrize("image_grows", [True, False], ids=["lazy-image", "static-article"])
async def test_a_long_article_at_the_step_cap(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, image_grows: bool
) -> None:
    image = (
        """<img alt=""><script>addEventListener('scroll', () => {
        document.querySelector('img').style.height = '60vh';
    }, {once:true});</script>"""
        if image_grows
        else ""
    )
    doc = await read(
        fixture_server,
        monkeypatch,
        "<main><h1>Static guide</h1><p style='height:600vh'>Complete text.</p>" + image + "</main>",
        steps=1,
    )
    assert "Complete text" in doc.markdown and not notices(doc)


async def test_list_follows_its_new_bottom_as_the_last_step_appends(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Latest samples</h1><ul style="line-height:60vh">
        <li>First sample</li><li>Second sample</li></ul></main>
        <script>addEventListener('scroll', () => {
            document.querySelector('ul').insertAdjacentHTML('beforeend','<li>Third sample</li>');
            window.scrollTo(0, document.documentElement.scrollHeight);
        }, {once:true});</script>""",
        steps=1,
    )
    assert "Third sample" in doc.markdown
    assert any("3 items observed" in w for w in notices(doc))


@pytest.mark.parametrize("scroll_cap", [True, False], ids=["scroll-cap", "settle-cap"])
async def test_deadline_interrupts_the_quiet_wait_after_a_batch(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, scroll_cap: bool
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Recent samples</h1><ol style="line-height:65vh">
        <li>First sample</li><li>Second sample</li></ol></main>
        <script>addEventListener('scroll', async () => {
            await fetch('/lazy-data?delay=200');
            document.querySelector('ol').insertAdjacentHTML('beforeend', '<li>Third sample</li>');
        }, {once:true});</script>""",
        seconds=0.5 if scroll_cap else 4,
        settle_s=8 if scroll_cap else 0.5,
    )
    assert "Third sample" in doc.markdown
    assert any("3 items observed" in w for w in notices(doc))


@pytest.mark.parametrize(
    "footer",
    [
        "<div><footer>Loading...</footer></div>",
        """<footer>
    <script>addEventListener('scroll', () => fetch('/lazy-data?delay=1500'), {once:true})</script>
    </footer>""",
    ],
    ids=["wrapped-marker", "unrelated-request"],
)
async def test_a_footer_loader_does_not_belong_to_the_static_list(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, footer: str
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Complete survey</h1><ol style="line-height:60vh">
        <li>First sample</li><li>Second sample</li></ol>"""
        + footer
        + "</main>",
        seconds=0.5,
    )
    assert "Second sample" in doc.markdown and not notices(doc)


@pytest.mark.parametrize("add_row", [False, True], ids=["rerender", "append"])
async def test_replacing_a_list_counts_only_extra_rows(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, add_row: bool
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Survey</h1><ol style="line-height:60vh">
        <li>First sample</li><li>Second sample</li></ol></main><script>
        addEventListener('scroll', () => {
            const list = document.querySelector('ol');
            list.innerHTML = list.innerHTML + 'ROW';
            list.style.paddingBottom = '20vh';
        }, {once:true});</script>""".replace("ROW", "<li>Third sample</li>" if add_row else ""),
        steps=1,
    )
    assert ("Third sample" in doc.markdown) is add_row
    if add_row:
        assert any("3 items observed" in w for w in notices(doc))
    else:
        assert not notices(doc)


async def test_time_cap_with_growth_before_the_last_step(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = await read(
        fixture_server,
        monkeypatch,
        """<main><h1>Field log</h1><ol><li style="height:2000px">Initial row</li></ol></main>
        <script>addEventListener('scroll', () => {
            document.querySelector('ol').insertAdjacentHTML('beforeend',
                '<li style="height:100000px">New row</li>');
        }, {once:true});</script>""",
        steps=1000,
        seconds=0.5,
    )
    assert "New row" in doc.markdown
    assert any("2 items observed" in w for w in notices(doc))
