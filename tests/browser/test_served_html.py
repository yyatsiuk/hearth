"""A page whose script draws an error screen over the article it was served with.

article-medium-airbnb, 2026-11-19: Chrome showed Medium's "something went wrong" screen
(HTTP 200) while the response held the article. The pages are the suite's own.
"""

import pytest
from tests.support.site_server import fixture_site

from hearth.engine import Engine

pytestmark = pytest.mark.browser

SENTENCE = "Every retry of a payment carries the key of its first attempt"


async def test_an_error_screen_drawn_over_the_served_article_reads_the_article() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            result = await engine.scrape_with_artifact(root + "error-screen-after-scripts")
    document = result.document
    assert document.ok, (document.status, document.block)
    assert SENTENCE in document.markdown
    assert document.tier == "browser" and document.meta["html_source"] == "served_html"
    assert "script_error_screen" in document.diagnostics.warnings
    # The capture keeps both: the screen Chrome showed and the response that was read.
    assert result.snapshot is not None and result.raw is not None


async def test_an_error_the_server_sent_stands() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "error-screen-served")
    assert document.status == "error"
    assert document.block is not None and document.block.kind == "error_page"
