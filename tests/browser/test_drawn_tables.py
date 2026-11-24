"""Use the real reader on script-drawn rows with no click or extra data fetch."""

import pytest

from conftest import PAGES
from hearth.config import Settings
from hearth.engine.router import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

_VIRTUAL = """
<title>Virtual fares</title><main><h1>Virtual fares</h1>
<div role="grid" aria-rowcount="31" aria-colcount="2">
  <div role="row" aria-rowindex="1">
    <span role="columnheader" aria-colindex="1">Route</span>
    <span role="columnheader" aria-colindex="2">Fare</span>
  </div>
  <div id="viewport" style="height:100px;overflow:auto">
    <div style="height:600px;position:relative" id="spacer"></div>
  </div>
</div>
<p>Public fares by route.</p>
<script>
const viewport = document.querySelector('#viewport'), spacer = document.querySelector('#spacer');
function show() {
    const first = Math.floor(viewport.scrollTop / 20);
    spacer.innerHTML = Array.from({length: 6}, (_, i) => first + i)
      .filter(i => i < 30).map(i =>
        '<div role="row" aria-rowindex="' + (i+2) + '" style="position:absolute;top:'+(i*20)+'px">'
        + '<a href="/route/'+i+'" role="gridcell" aria-colindex="1">Route '+i+'</a> '
        + '<span role="gridcell" aria-colindex="2">$'+(100+i)+'</span></div>').join('');
}
viewport.addEventListener('scroll', show);
setTimeout(show, 850);
</script>
"""

_LOADED = """
<title>Public speeds</title><main><h1>Public speeds</h1><table class="dataTable" id="speeds">
<thead><tr><th>Route</th><th>Speed</th></tr></thead>
<tbody><tr><td>East</td><td>12</td></tr><tr><td>West</td><td>13</td></tr></tbody>
</table><p>Showing 1 to 2 of 4 entries</p>
<button aria-label="Next page" aria-controls="speeds"
  onclick="document.querySelector('tbody').remove()">Next</button>
</main>
<script>
window.DataTable = {
  isDataTable: t => t.id === 'speeds',
  Api: class {
    constructor(t) { this.table = t; this.page = {info: () =>
      ({start: 0, end: 2, recordsDisplay: 4})}; }
    rows() { return {data: () => ({toArray: () =>
      [{name:'East', speed:12}, {name:'West', speed:13},
       {name:'South', speed:14}, {name:'North', speed:15}]})}; }
    columns() { return {dataSrc: () => ({toArray: () => ['name', 'speed']})}; }
  }
};
</script>
"""


@pytest.mark.parametrize(
    ("html", "present", "size"),
    [
        (_VIRTUAL, ("[Route 29]", "$129"), 30),
        (_LOADED, ("| North | 15 |", "| South | 14 |"), 4),
    ],
)
async def test_reader_recovers_rows_without_clicking(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
    html: str,
    present: tuple[str, str],
    size: int,
) -> None:
    monkeypatch.setitem(PAGES, "/drawn-table", html)
    settings = Settings(http_first={"enabled": False})
    options = ScrapeOptions(fresh=True, fallback=False, timeout_s=12)
    async with Engine(settings, passes=None) as engine:
        doc = await engine.scrape(fixture_server + "/drawn-table", options)
    assert doc.ok, doc
    assert all(value in doc.markdown for value in present), doc.markdown
    assert sum(line.startswith("| ") for line in doc.markdown.splitlines()) == size + 2
    assert not any("for the rest" in warning for warning in doc.diagnostics.warnings)


async def test_does_not_mix_filtered_html_and_mismatched_data(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/drawn-table", _LOADED.replace("speed:12", "speed:99"))
    settings = Settings(http_first={"enabled": False})
    options = ScrapeOptions(fresh=True, fallback=False, timeout_s=8)
    async with Engine(settings, passes=None) as engine:
        doc = await engine.scrape(fixture_server + "/drawn-table", options)
    assert doc.ok and "| East | 12 |" in doc.markdown
    assert "| North |" not in doc.markdown
    assert any("2 of 4 rows captured" in item for item in doc.diagnostics.warnings)
