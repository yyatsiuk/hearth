import pytest

from conftest import PAGES
from hearth.config import Settings, SettleSettings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("deferred", [False, True])
async def test_scroll_retains_articles_removed_by_virtualization(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, deferred: bool
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/virtual-thread",
        """<title>Virtual thread</title><style>.hidden { display:none }</style>
        <main style="height:3000px">
        <article id="anchor"><p>A permanent introduction anchors the thread.</p></article>
        <article id="first"><p>The first reply survives scrolling down.</p></article>
        <div style="margin-top:900px"><div id="later"><h2>Later reply</h2></div></div>
        </main><script>
        let previousDown = false;
        addEventListener('scroll', () => {
            const down = scrollY > 500;
            if (down === previousDown) return;
            previousDown = down;
            document.getElementById('first').outerHTML = down
                ? '<div id="first"><h2>First reply</h2></div>'
                : '<article id="first"><p>The first reply survives scrolling down.</p></article>';
            document.getElementById('later').outerHTML = down
                ? '<article id="later"><p>The later reply survives returning to the top.</p>'
                  + '<p class="hidden">Hidden secret must stay hidden.</p></article>'
                : '<div id="later"><h2>Later reply</h2></div>';
        });</script>""".replace(
            '<article id="later">',
            '<article id="later" style="content-visibility:auto">'
            if deferred
            else '<article id="later">',
        ),
    )
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(fixture_server + "/virtual-thread")
    assert result.document.status == "ok", result.document.error
    assert "The first reply survives scrolling down." in result.document.markdown
    assert "The later reply survives returning to the top." in result.document.markdown
    assert "Hidden secret" not in result.document.markdown


@pytest.mark.parametrize("steps,append_later", [(32, False), (2, False), (32, True)])
async def test_numbered_virtual_thread_capture_is_bounded_and_reports_missing_posts(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, steps: int, append_later: bool
) -> None:
    monkeypatch.setitem(
        PAGES,
        "/long-thread",
        """<title>Long virtual thread</title><main></main><script>
        const main = document.querySelector('main');
        for (let i=1; i<=20; i++) {
            const post = document.createElement(i<=2 ? 'article' : 'div');
            post.id = 'post_' + i; post.style.height = '900px';
            post.innerHTML = '<h2>Reply ' + i + '</h2>'
                + (i<=2 ? '<p>Reply body number ' + i + ' is readable.</p>' : '');
            main.append(post);
        }
        addEventListener('scroll', () => {
            for (const old of [...main.children]) {
                const near = Math.abs(old.getBoundingClientRect().top) < 1800;
                const post = document.createElement(near ? 'article' : 'div');
                post.id = old.id; post.style.height = '900px';
                const number = old.id.slice(5);
                post.innerHTML = '<h2>Reply ' + number + '</h2>'
                    + (near ? '<p>Reply body number ' + number + ' is readable.</p>' : '');
                old.replaceWith(post);
            }
        });
        APPEND_LATER
        </script>""".replace(
            "APPEND_LATER",
            """let appended = false;
            addEventListener('scroll', () => {
                if (appended || scrollY + innerHeight < document.documentElement.scrollHeight)
                    return;
                appended = true;
                setTimeout(() => {
                    main.insertAdjacentHTML('beforeend',
                        '<div id="post_21" style="height:900px"><h2>Reply 21</h2></div>');
                }, 250);
            });"""
            if append_later
            else "",
        ),
    )
    settings = Settings(settle=SettleSettings(virtual_scroll_max_steps=steps))
    async with Engine(settings) as engine:
        result = await engine.scrape(fixture_server + "/long-thread")
    assert result.status == "ok", result.error
    assert "Reply body number 1 is readable." in result.markdown
    complete = steps == 32 and not append_later
    assert ("Reply body number 20 is readable." in result.markdown) is (steps == 32)
    assert ("virtualized_content_limit" in result.diagnostics.warnings) is not complete
