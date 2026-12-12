"""The gold window's extractor, run in Chrome on shop layouts it must read."""

import json

import pytest
from evals.capability.capture_bench import _JS
from playwright.async_api import async_playwright

LIST_UNDER_HEADING = """<html><body>
<h1>Trail Tent</h1><p>Free shipping: on orders over $50</p>
<section><h2>Specification</h2>
<div><ul><li>Material: Polyester</li><li>Capacity: 4 people</li><li>Plain bullet</li>
<li><b>Weight:</b> 9 lb</li></ul></div></section>
<ul><li>Returns: 30 days</li></ul>
</body></html>"""


@pytest.mark.browser
async def test_label_value_list_items_under_a_specifications_heading_are_rows() -> None:
    async with async_playwright() as playwright:
        chrome = await playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = await chrome.new_page()
            await page.set_content(LIST_UNDER_HEADING)
            reply = json.loads(await page.evaluate(_JS))
        finally:
            await chrome.close()
    rows = [(row["label"], row["value"]) for row in reply["specs"]]
    assert ("Material", "Polyester") in rows and ("Capacity", "4 people") in rows
    assert rows.count(("Weight", "9 lb")) == 1
    assert ("Returns", "30 days") not in rows
    assert not any(label == "Free shipping" for label, _ in rows)
