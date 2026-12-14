"""W1's second-cycle extractor, run in Chrome on synthetic shop layouts the first one missed."""

import json

import pytest
from evals.capability.capture_bench import _JS, _JS_WIDE, _OPEN_WIDE
from playwright.async_api import async_playwright

LAYOUTS = """<html><head>
<script type="application/ld+json">{"@type":"Product","additionalProperty":
[{"@type":"PropertyValue","name":"Voltage","value":"18 V"}]}</script></head><body>
<h1>Trail Tent</h1><p>Returns: 30 days</p>
<div class="spec-row"><span class="spec-label">Material</span>
<span class="spec-value">Polyester</span></div>
<div class="spec-row" style="display:none"><span class="spec-label">Hidden</span>
<span class="spec-value">no</span></div>
<div role="table"><div role="row"><span role="rowheader">Weight</span>
<span role="cell">9 lb</span></div></div>
<h3>Product Details</h3><div><p>Fabric: Ripstop</p><p>Poles: Aluminum</p>
<div><div>Doors</div><div>2</div></div>
<div><span>Stakes</span><br><i></i><span>12</span></div></div>
<h4>Description</h4><ul><li>Rainfly: Included</li></ul>
<details open><summary>Item details</summary><div><span class="k">Region</span>
<a class="v">Alps</a><span class="k">Season</span><a class="v">3-season</a></div></details>
<table><tr><th>Capacity</th><td>4 people</td></tr></table>
<div class="attr"><span class="attr-name">Capacity</span><span class="attr-value">5</span></div>
<div class="a"><span class="a-label">Color</span><span class="a-value">Green</span></div>
<div class="a"><span class="a-label">Color</span><span class="a-value">Blue</span></div>
</body></html>"""

ACCORDIONS = """<html><body><h1>Lamp</h1>
<button id="closed" onclick="var r=document.getElementById('r1');r.hidden=!r.hidden">
Details</button><div id="r1" hidden><p>Bulb: LED</p></div>
<button id="open" onclick="var r=document.getElementById('r2');r.hidden=!r.hidden">
Specifications</button><div id="r2"><p>Shade: Linen</p></div>
<details><summary>Features</summary><p>Switch: Dimmer</p></details>
<a href="/elsewhere" onclick="document.title='left'">Details</a>
</body></html>"""


def _links() -> str:
    menu = "".join(f'<a href="https://shop.example/menu/{i}">m</a>' for i in range(300))
    tiles = "".join(f'<a href="https://shop.example/p/{i}">p</a>' * 2 for i in range(150))
    return f"<html><body><nav>{menu}</nav><main>{tiles}</main></body></html>"


async def _read(html: str, *scripts: str) -> list[object]:
    async with async_playwright() as playwright:
        chrome = await playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = await chrome.new_page()
            await page.set_content(html)
            return [await page.evaluate(script) for script in scripts]
        finally:
            await chrome.close()


def _rows(reply: object) -> list[tuple[str, str]]:
    assert isinstance(reply, str)
    return [(row["label"], row["value"]) for row in json.loads(reply)["specs"]]


@pytest.mark.browser
async def test_wide_rows_come_from_visible_pairs_grids_and_detail_sections() -> None:
    narrow, wide = await _read(LAYOUTS, _JS, _JS_WIDE)
    rows = _rows(wide)
    for row in [
        ("Material", "Polyester"),
        ("Weight", "9 lb"),
        ("Fabric", "Ripstop"),
        ("Poles", "Aluminum"),
        ("Doors", "2"),
        ("Stakes", "12"),
        ("Rainfly", "Included"),
        ("Region", "Alps"),
        ("Season", "3-season"),
    ]:
        assert row in rows and row not in _rows(narrow)
    labels = [label for label, _ in rows]
    # Hidden, JSON-LD-only and conflicting rows are not read, and the first extractor's
    # label stays one row.
    assert not {"Hidden", "Voltage", "Color", "Returns"} & set(labels)
    assert labels.count("Capacity") == 1 and ("Capacity", "4 people") in rows


@pytest.mark.browser
async def test_wide_opening_opens_closed_sections_and_leaves_open_ones() -> None:
    clicked, reply, title = await _read(ACCORDIONS, _OPEN_WIDE, _JS_WIDE, "document.title")
    rows = _rows(reply)
    assert ("Bulb", "LED") in rows and ("Shade", "Linen") in rows
    assert ("Switch", "Dimmer") in rows
    assert clicked == 2 and title != "left"


@pytest.mark.browser
async def test_wide_links_are_distinct_and_content_first() -> None:
    narrow, wide = await _read(_links(), _JS, _JS_WIDE)
    assert isinstance(narrow, str) and isinstance(wide, str)
    first = json.loads(narrow)["links"]
    links = json.loads(wide)["links"]
    assert len(first) == 80 and not any("/p/" in url for url in first)
    assert len(links) == 400 and len(set(links)) == 400
    assert links[:150] == [f"https://shop.example/p/{i}" for i in range(150)]
