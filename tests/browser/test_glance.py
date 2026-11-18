"""A glance: the read a deep search uses to order results. Real Chrome, local fixture."""

import pytest

from conftest import PAGES
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.request_context import glance

pytestmark = pytest.mark.browser

_INTRO = " ".join(f"A queue holds work until a worker is free, point {n}." for n in range(1, 13))
_PAGE = f"""<main style="min-height:6000px"><h1>Field guide to queues</h1><p>{_INTRO}</p></main>
<script>addEventListener('scroll', () => {{
  if (!document.querySelector('#late')) {{
    const p = document.createElement('p'); p.id = 'late';
    p.innerText = 'LATECHAPTER arrives only once the page is scrolled, as lazy sections do.';
    document.querySelector('main').append(p);
  }}
}});</script>"""


async def test_a_glance_reads_what_is_there_without_the_scroll_pass(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/late-chapter", _PAGE)
    url = f"{fixture_server}/late-chapter"
    async with Engine() as engine:
        with glance():
            quick = await engine.scrape(url, ScrapeOptions(fresh=True))
        assert quick.ok, (quick.status, quick.error)
        # Not in the page cache: the next scrape reads the page itself.
        assert await engine.cache.get(url, ScrapeOptions()) is None
        full = await engine.scrape(url)
    assert "point 12" in quick.markdown and "LATECHAPTER" not in quick.markdown
    assert "LATECHAPTER" in full.markdown  # the scroll pass of a full read loads it
    assert not quick.diagnostics.scroll_ms and full.diagnostics.scroll_ms
