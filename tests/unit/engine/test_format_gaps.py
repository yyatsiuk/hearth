"""A .tsv address is a table file, a YAML body is text, an image without alt keeps its address."""

from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine.direct.client import RawResource, looks_direct
from hearth.engine.direct.resources import from_raw
from hearth.engine.snapshot.page import Rect
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused, table_url
from tests.unit.engine.test_extraction import md, n
from tests.unit.engine.test_table_downloads import _engine

TSV = "station\tmonth\trainfall_mm\n" + "".join(
    f"Harbor {i}\t2026-{1 + i % 9:02d}\t{40 + i}\n" for i in range(30)
)


@pytest.mark.slow
async def test_a_tsv_address_is_read_as_a_table_file() -> None:
    url = "https://data.example-forum.com/rain.tsv"
    # .tsv.gz already was; a plain .tsv went to Chrome as a page.
    assert table_url(url) and looks_direct(url)
    response = httpx.Response(
        200, content=TSV.encode(), headers={"content-type": "text/tab-separated-values"}
    )
    engine = _engine({url: response})
    try:
        with focused("Harbor 17 rainfall_mm", 2400):
            doc = await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()
    assert doc.ok and doc.tier == "direct", doc.block
    assert "Harbor 17" in doc.markdown and "| 57 |" in doc.markdown


@pytest.mark.parametrize("media", ["application/yaml", "text/yaml"])
def test_a_yaml_body_is_read_as_text(media: str) -> None:
    body = b"service: relay\nreplicas: 3\nstandby:\n  promote_after_s: 30\n"
    raw = RawResource(
        "https://docs.example-forum.com/deploy",
        "https://docs.example-forum.com/deploy",
        200,
        {"content-type": media},
        body,
        datetime.now(UTC),
    )
    doc = from_raw(raw)
    assert doc is not None and doc.ok and doc.content_type == "text", doc
    assert "promote_after_s: 30" in doc.markdown


def test_an_image_without_alt_keeps_its_address_when_images_are_asked_for() -> None:
    for image in (n("img", alt="", src="/chart.png"), n("img", src="/chart.png")):
        assert md(image, images=True) == "![](https://example.com/chart.png)"
        assert md(image) == ""  # without images=true it stays out, as before
    # A tracking pixel is still not an image of the page.
    pixel = replace(n("img", src="/pixel.gif"), rect=Rect(200, 100, 1, 1))
    assert md(pixel, images=True) == ""
