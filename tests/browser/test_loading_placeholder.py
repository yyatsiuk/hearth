"""A page that shows only its loading placeholder has not finished rendering."""

import pytest
from tests.support.site_server import fixture_site

from hearth.config import Settings, SettleSettings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


@pytest.mark.parametrize(
    ("path", "needle"),
    [
        # Redoc API references show "Loading ..." until their OpenAPI file is parsed.
        ("loading-placeholder", "Create a container from an image with the given configuration."),
        ("loading-status", "Place an order for the products on the menu."),
    ],
)
async def test_loading_placeholder_waits_for_the_drawn_content(path: str, needle: str) -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + path)
    assert document.ok, document.error
    assert needle in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert 1100 <= document.diagnostics.settle_ms < 3000, document.diagnostics


async def test_placeholder_left_at_the_cap_is_reported_not_rendered() -> None:
    with fixture_site() as root:
        async with Engine(Settings(settle=SettleSettings(max_s=0.6))) as engine:
            document = await engine.scrape(root + "loading-placeholder-forever")
    assert document.status == "error", document.markdown
    assert document.block is not None and document.block.kind == "not_rendered"
    assert document.markdown == ""


async def test_a_loader_that_never_clears_beside_an_article_does_not_hold_the_read() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "loading-status-beside-article")
    assert document.ok, document.error
    assert "calls every waiting vessel in by radio" in document.markdown
    assert document.diagnostics.settle_ms is not None
    # Far under the 8 s cap a pending page is held to.
    assert document.diagnostics.settle_ms < 3000, document.diagnostics
