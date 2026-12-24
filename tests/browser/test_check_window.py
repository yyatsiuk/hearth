"""A check window that a page's script lays over it: the second try reads the page, or the
refusal is the answer; a page readable under the window keeps its text."""

import pytest
from tests.support.probe_site import serve

from hearth.config import Settings
from hearth.engine.router import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

MENU = "".join(f"<a href='/d/{n}'>Garden tools department {n}</a> " for n in range(120))
TEXT = "".join(
    f"<p>Lamp note {n}: the keeper lights the lamp every evening before the tide turns, and "
    "writes the hour, the wind and the state of the wick into the harbour book.</p>"
    for n in range(20)
)
WINDOW = (
    "<div id='px-captcha-modal' style='position:fixed;inset:0;background:white'>"
    "<p>One more step before we continue.</p></div>"
)


def shop(text: str, script: str) -> str:
    return (
        f"<title>Harbour lamp</title><nav>{MENU}</nav><main><h1>Harbour lamp</h1>"
        f"<div id='text'>{text}</div></main><script>{script}</script>"
    )


async def test_a_page_held_behind_a_check_window_gets_the_second_try() -> None:
    held = (
        f"if (navigator.webdriver) document.body.insertAdjacentHTML('beforeend', {WINDOW!r});"
        f"else document.getElementById('text').innerHTML = {TEXT!r};"
    )
    with serve() as origin:
        origin.html["/lamp"] = shop("<p>A lamp for the harbour.</p>", held)
        url = origin.url("/lamp", host="127.0.0.1")
        async with Engine(Settings(browser_recovery={"enabled": True})) as engine:
            first = await engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=False))
            assert first.status == "blocked" and first.block and first.block.kind == "perimeterx"
            assert not first.markdown
            second = await engine.scrape(url, ScrapeOptions(fresh=True))
    assert second.ok and second.tier == "browser_recovery"
    assert "Lamp note 19" in second.markdown


async def test_a_page_readable_under_a_check_window_keeps_its_text() -> None:
    with serve() as origin:
        origin.html["/lamp"] = shop(TEXT, "") + WINDOW
        url = origin.url("/lamp", host="127.0.0.1")
        async with Engine() as engine:
            document = await engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=False))
    assert document.ok and "Lamp note 19" in document.markdown
