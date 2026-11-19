"""A page whose load event never fires is waited for once per read, not twice."""

import pytest

from conftest import PAGES
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

# A long static essay: taller than the viewport, so the read also makes its scroll pass.
ESSAY = "".join(f"<p>Paragraph {i}: " + "plain essay prose " * 30 + "</p>" for i in range(40))
# A tracking pixel whose host does not answer within the read keeps the page `interactive`
# (article-pg-startupideas).
STUCK_PIXEL = '<img src="/slow-image?delay=9000" width="1" height="1" alt="">'


async def test_the_load_grace_is_spent_once_per_read(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/stuck-pixel", f"<main><h1>Essay</h1>{ESSAY}{STUCK_PIXEL}</main>")
    async with Engine() as engine:
        # Exclude the one-time Chrome launch from the measured read.
        await engine.scrape(fixture_server + "/article", ScrapeOptions(fresh=True))
        doc = await engine.scrape(fixture_server + "/stuck-pixel", ScrapeOptions(fresh=True))
    assert doc.ok, doc.error
    assert "Paragraph 0" in doc.markdown and "Paragraph 39" in doc.markdown
    # The wait before the scroll pass keeps its 2.5 s grace for the load event...
    assert doc.diagnostics.settle_ms is not None and doc.diagnostics.settle_ms >= 2400
    # ...and the wait after it no longer starts a second one (it took 2.6 s more on main).
    assert doc.diagnostics.scroll_ms is not None and doc.diagnostics.scroll_ms < 1500
