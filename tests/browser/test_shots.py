from pathlib import Path

import pytest

from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


async def test_screenshots_save_the_page_top_and_each_visual(fixture_server: str) -> None:
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/diagram", ScrapeOptions(screenshots=True))
    assert doc.status == "ok", doc.error
    files = [Path(line.rsplit(": ", 1)[1]) for line in doc.markdown.splitlines() if ".png" in line]
    # The first screen, the inline SVG diagram and the SVG image; the 16 px icon is skipped.
    assert len(files) == 3, doc.markdown
    assert all(path.read_bytes().startswith(b"\x89PNG") for path in files)
    assert "Page top (page, " in doc.markdown and "(svg, 320x160)" in doc.markdown
