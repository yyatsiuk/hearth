"""A PDF Chrome was sent to, too slow for the call: Chrome asks for its end, then for the rest."""

import re

import pytest
from tests.support.slow_file import padded_pdf, slow_file

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


async def test_chrome_goes_on_with_a_file_it_could_not_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.unfinished._END_BYTES", 16_000)
    monkeypatch.setattr("hearth.engine.direct.second_connection._LOOK_S", 1e9)  # It stays alone.
    settings = Settings(http_first={"enabled": False}, browser={"mode": "headless"})
    with slow_file(padded_pdf(60)) as site:
        site.speed = 150_000  # 20 seconds for 3 MB.
        async with Engine(settings) as engine:
            first = await engine.scrape(site.url("/lamps"), ScrapeOptions(timeout_s=15))
            assert first.ok and first.tier == "browser", first.error
            last = int(first.meta["pdf_last_page"])
            assert 5 < last < 60 and f"Sheet {last} lists" in first.markdown
            assert "pdf_unfinished" in first.diagnostics.warnings
            site.speed = 50_000_000
            rest = await engine.scrape(site.url("/lamps"), ScrapeOptions(first_page=last + 1))
        assert rest.ok and "pdf_unfinished" not in rest.diagnostics.warnings
        pages = [int(n) for n in re.findall(r"Sheet (\d+) lists", rest.markdown)]
        assert pages == list(range(last + 1, 61))
        assert site.asked[0] is None and len(site.asked) == 3
        ranges = [re.fullmatch(r"bytes=(\d+)-(\d+)", asked or "") for asked in site.asked[1:]]
        end, middle = ranges
        assert end and middle and int(middle[2]) + 1 == int(end[1]) and int(middle[1]) > 500_000


async def test_chrome_gets_help_from_a_second_connection() -> None:
    settings = Settings(http_first={"enabled": False}, browser={"mode": "headless"})
    with slow_file(padded_pdf(60)) as site:
        site.speed = 150_000  # 20 seconds for 3 MB.
        async with Engine(settings) as engine:
            read = await engine.scrape(site.url("/lamps"), ScrapeOptions(timeout_s=60))
    assert read.ok and read.tier == "browser", read.error
    assert "pdf_unfinished" not in read.diagnostics.warnings
    assert [int(n) for n in re.findall(r"Sheet (\d+) lists", read.markdown)] == list(range(1, 61))
    assert site.asked[0] is None and len(site.asked) == 3 and all(site.asked[1:])
    assert site.sent[None] < 0.9 * len(site.body)  # Chrome stopped where the part begins.
