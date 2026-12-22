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


async def test_a_spinner_with_no_name_holds_the_read_until_the_content_is_drawn() -> None:
    # 2026-11-19: a Weights & Biases report was read as its maintenance notice (26 words)
    # while three animated dots were still on screen; the report came a few seconds later.
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "spinner-unlabelled")
    assert document.ok, document.error
    assert "does not depend on the batch size" in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert 1400 <= document.diagnostics.settle_ms < 4000, document.diagnostics


@pytest.mark.parametrize(
    ("path", "needle"),
    [
        # The article is there: a spinner below it that never stops is not waited for.
        ("spinner-beside-article", "calls every waiting vessel in by radio"),
        # A large endless animation on a short page is decoration.
        ("animated-banner-short-page", "The new release ships on Friday."),
    ],
)
async def test_an_endless_animation_that_is_not_a_spinner_does_not_hold_the_read(
    path: str, needle: str
) -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + path)
    assert document.ok, document.error
    assert needle in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert document.diagnostics.settle_ms < 3000, document.diagnostics


async def test_a_page_that_asks_the_reader_to_wait_holds_the_read() -> None:
    # 2026-12-19: a law page showed "the text is being formatted, wait a few seconds" and was
    # read as that notice (36 words); its text came seconds later.
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "wait-notice")
    assert document.ok, document.error
    assert "The coast line runs every ten minutes" in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert 3600 <= document.diagnostics.settle_ms < 8500, document.diagnostics


async def test_a_line_that_names_what_is_being_loaded_holds_the_read() -> None:
    # 2026-12-22: a dashboard was read as its filters and "Loading table data..." (28 words);
    # the table came a second later.
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "loading-line-beside-filters")
    assert document.ok, document.error
    assert "North quay" in document.markdown and "412" in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert 3400 <= document.diagnostics.settle_ms < 8500, document.diagnostics


async def test_a_widget_still_loading_below_a_finished_post_does_not_hold_the_read() -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await engine.scrape(root + "loading-comments-short-post")
    assert document.ok, document.error
    assert "The garden opens again in April." in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert document.diagnostics.settle_ms < 3000, document.diagnostics
