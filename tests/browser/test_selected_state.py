"""Read live properties that were changed after the HTML was parsed."""

import pytest

from conftest import PAGES
from hearth.config import Settings
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.router import Engine
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

_HTML = """
<title>Route fares</title><main><h1>Route fares</h1>
<section>
  <label for="period">Period</label>
  <select id="period"><option selected>Winter</option><option>Spring</option></select>
  <fieldset><legend>Payment</legend>
    <label><input name="pay" type="radio" id="invoice" checked>Invoice</label>
    <label><input name="pay" type="radio" id="cash">Cash</label>
  </fieldset>
  <label>Origin <input id="origin" value="Old City"></label>
  <label>Departure <input type="date" id="departure"></label>
  <label>Destination <input id="destination" value="Stale City"></label>
  <label>Access <input id="access" type="password"></label>
  <table><thead><tr><th>Route</th><th>Rate</th></tr></thead>
  <tbody><tr><td>West</td><td>$18</td></tr><tr><td>East</td><td>$20</td></tr></tbody></table>
</section></main>
<script>
document.querySelector('#period').selectedIndex = 1;
document.querySelector('#cash').checked = true;
document.querySelector('#origin').value = 'River City';
document.querySelector('#departure').value = '2027-02-05';
document.querySelector('#destination').value = '';
document.querySelector('#access').value = ['Private', 'credential'].join(' ');
</script>
"""


async def test_public_read_replays_current_control_properties(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/selected-state", _HTML)
    options = ScrapeOptions(fresh=True, fallback=False)
    async with Engine(Settings(http_first={"enabled": False}), passes=None) as engine:
        result = await engine.scrape_with_artifact(fixture_server + "/selected-state", options)
    assert result.document.ok, result.document
    assert result.snapshot is not None
    saved = result.snapshot.to_json()
    assert "Private credential" not in saved
    for doc in (result.document, from_snapshot(PageSnapshot.from_json(saved), options)):
        selection = "Current selections: Period: Spring · Payment: Cash"
        assert selection + " · Origin: River City · Departure: 2027-02-05" in doc.markdown
        assert doc.markdown.index(selection) < doc.markdown.index("| Route | Rate |")
        assert all(
            value not in doc.markdown for value in ("Winter", "Invoice", "Old City", "Stale City")
        )
