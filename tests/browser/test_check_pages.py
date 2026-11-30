"""A site's own check is waited for while it clears itself, and reported if it does not."""

import pytest

from hearth.config import Settings, SettleSettings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser
NO_RECOVERY = {"enabled": False}


async def test_a_check_that_passes_by_itself_is_waited_for(fixture_server: str) -> None:
    async with Engine(Settings(browser_recovery=NO_RECOVERY)) as engine:
        doc = await engine.scrape(fixture_server + "/shield-check", ScrapeOptions(fresh=True))
    assert doc.ok and doc.title == "Fixture article"
    assert "preserves useful content" in doc.markdown and "Verified" not in doc.markdown


async def test_a_check_that_never_passes_is_reported_as_the_check(fixture_server: str) -> None:
    settings = Settings(settle=SettleSettings(challenge_max_s=1.5), browser_recovery=NO_RECOVERY)
    async with Engine(settings) as engine:
        doc = await engine.scrape(fixture_server + "/shield-stuck", ScrapeOptions(fresh=True))
    assert doc.status == "blocked" and doc.block is not None
    assert doc.block.kind == "waf_generic" and doc.markdown == ""


async def test_a_page_that_draws_nothing_is_an_error_and_a_short_page_is_not(
    fixture_server: str,
) -> None:
    async with Engine(Settings(browser_recovery=NO_RECOVERY)) as engine:
        blank = await engine.scrape(fixture_server + "/blank", ScrapeOptions(fresh=True))
        thin = await engine.scrape(fixture_server + "/thin", ScrapeOptions(fresh=True))
    assert blank.status == "error" and blank.block is not None
    assert blank.block.kind == "not_rendered" and "rendered no text" in blank.block.evidence
    assert thin.ok and "Closed today." in thin.markdown
    assert "thin_content" in thin.diagnostics.warnings
