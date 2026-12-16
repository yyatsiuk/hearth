"""A stable navigation shell does not mean the article has finished loading."""

import pytest
from tests.support.site_server import fixture_site
from tests.support.warm_read import read_warm

from hearth.config import Settings, SettleSettings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


async def test_breadcrumb_shell_waits_for_delayed_article() -> None:
    with fixture_site() as root:
        async with Engine(Settings(settle=SettleSettings(max_s=3))) as engine:
            document = await engine.scrape(root + "breadcrumb-shell")
    assert document.ok, document.error
    assert (
        "The complete article arrived after the unlabelled breadcrumb shell." in document.markdown
    )
    assert document.diagnostics.settle_ms is not None
    assert 900 <= document.diagnostics.settle_ms < 2000, document.diagnostics


async def test_breadcrumb_shell_still_obeys_maximum_wait() -> None:
    with fixture_site() as root:
        async with Engine(Settings(settle=SettleSettings(max_s=0.4))) as engine:
            document = await engine.scrape(root + "breadcrumb-shell")
    assert "The complete article arrived" not in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert 350 <= document.diagnostics.settle_ms < 700, document.diagnostics


@pytest.mark.parametrize(
    ("path", "needle"),
    [("static-heading-only", None), ("static-unicode-prose", "具体的な手順を説明します。")],
)
async def test_static_main_keeps_short_fast_path(path: str, needle: str | None) -> None:
    with fixture_site() as root:
        async with Engine() as engine:
            document = await read_warm(engine, root + path)
    if needle is None:
        assert (
            document.status == "error" and document.block and document.block.kind == "not_rendered"
        )
        assert "Only the page title" in document.block.evidence
    else:
        assert document.ok and needle in document.markdown
    assert document.diagnostics.settle_ms is not None
    assert document.diagnostics.settle_ms < 500, document.diagnostics
