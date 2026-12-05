import pytest

from conftest import PAGES
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


@pytest.mark.parametrize(
    ("growing", "steps", "warns"),
    [(False, 2, False), (True, 2, True), (True, 1, True)],
    ids=["static", "capped-before-new-end", "appended-on-last-step"],
)
async def test_bounded_scroll_reports_only_the_list_that_kept_growing(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, growing: bool, steps: int, warns: bool
) -> None:
    body = """<main><h1>Field samples</h1><ol></ol></main><script>
        function append() {
            const list = document.querySelector('ol');
            for (let i=0;i<3;i++) {
                const li = document.createElement('li');
                li.textContent = 'Sample number ' + (list.children.length + 1);
                li.className = list.children.length % 2 ? 'odd' : 'even';
                li.style.height='40vh'; list.append(li);
            }
        }
        append();
        if (GROW) addEventListener('scroll', () => {
            if (scrollY + innerHeight >= document.documentElement.scrollHeight) append();
        });
        </script>""".replace("GROW", str(growing).lower())
    monkeypatch.setitem(PAGES, "/field-samples", body)
    async with Engine(Settings(settle=SettleSettings(scroll_max_steps=steps))) as engine:
        doc = await engine.scrape(fixture_server + "/field-samples")
    count = doc.markdown.count("Sample number")
    assert doc.ok and count >= 3
    notices = [w for w in doc.diagnostics.warnings if "while scrolling" in w]
    assert (count > 3) is growing
    if warns:
        assert len(notices) == 1
        assert f"{count} items observed" in notices[0]
    else:
        assert not notices


@pytest.mark.parametrize("offset", [0, 8000], ids=["already-passed", "early-update-ahead"])
async def test_finished_list_in_a_long_article_is_not_partial(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, offset: int
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/finished-list",
        """<main><h1>Guide</h1><ol style="margin-top:OFFSETpx"><li>First</li><li>Second</li></ol>
        <article style="height:10000px"><p>This part of the guide is already complete.</p>
        </article></main><script>addEventListener('scroll', () => {
            const li = document.createElement('li');
            li.style.height = '100px';
            li.textContent = 'Third and final sample';
            document.querySelector('ol').append(li);
        }, {once:true});</script>""".replace("OFFSET", str(offset)),
    )
    async with Engine(Settings(settle=SettleSettings(scroll_max_steps=5))) as engine:
        doc = await engine.scrape(fixture_server + "/finished-list")
    assert doc.ok and "Third and final sample" in doc.markdown
    assert not any("while scrolling" in w for w in doc.diagnostics.warnings)


@pytest.mark.parametrize("appends", [11, 12])
async def test_step_cap_with_unreached_appended_rows(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, appends: int
) -> None:
    body = """<style>li {height:2000px}</style><main><h1>Field log</h1>
        <ol><li>Observation 1</li></ol></main><script>
        const list = document.querySelector('ol');
        addEventListener('scroll', () => {
            if (list.children.length > APPENDS) return;
            const row = document.createElement('li');
            row.textContent = 'Observation ' + (list.children.length + 1);
            list.append(row);
        });</script>""".replace("APPENDS", str(appends))
    monkeypatch.setitem(PAGES, "/field-log", body)
    async with Engine(Settings(settle=SettleSettings(scroll_max_steps=12))) as engine:
        doc = await engine.scrape(fixture_server + "/field-log")
    count = doc.markdown.count("Observation ")
    assert doc.ok and count == appends + 1
    assert any(
        f"{count} items observed" in warning and "scroll limit" in warning
        for warning in doc.diagnostics.warnings
    ), doc.diagnostics.warnings
