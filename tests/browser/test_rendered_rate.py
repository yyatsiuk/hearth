"""A trusted host's placeholder is filled by the page's script in this read."""

import pytest

from conftest import PAGES
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


async def test_http_first_renders_unfilled_rate(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = fixture_server + "/rates"
    explanation = "The rate shown applies to this term and is updated every business day. "
    monkeypatch.setitem(
        PAGES,
        "/rates",
        f"<title>Term rates</title><main><h2 id='rate'>NaN APY</h2><p>{explanation * 5}</p></main>"
        "<script>document.getElementById('rate').textContent = '4.45% APY'</script>",
    )
    async with Engine() as engine:
        agreements = engine.settings.http_first.agreements
        for _ in range(agreements):
            await engine.http_first.store.compared(url, True, agreements)
        result = await engine.scrape(url, ScrapeOptions(fresh=True))
    assert result.ok and result.tier == "browser"
    assert "4.45% APY" in result.markdown and "NaN" not in result.markdown
