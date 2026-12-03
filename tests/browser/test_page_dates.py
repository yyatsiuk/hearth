"""The browser and the browser-free reader find the same dates in the same markup."""

import pytest

from conftest import DATED, DATED_LAST_MODIFIED
from hearth.engine import Engine
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

KEYS = ("published_time", "modified_time", "http_last_modified")


async def test_rendered_and_plain_readings_carry_the_same_dates(fixture_server: str) -> None:
    url = fixture_server + "/dated"
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(url, ScrapeOptions(fresh=True))
    rendered = result.document
    assert rendered.ok and rendered.tier == "browser", rendered.error
    plain = read_plain(
        RawResource(
            url,
            url,
            200,
            {"content-type": "text/html; charset=utf-8", "last-modified": DATED_LAST_MODIFIED},
            DATED.encode(),
            rendered.fetched_at,
        ),
        ScrapeOptions(),
    )
    dates = {key: rendered.meta.get(key) for key in KEYS}
    assert dates == {
        "published_time": "2019-04-16T22:01:01+00:00",
        "modified_time": None,
        "http_last_modified": "2026-10-26T15:01:55+00:00",
    }
    assert {key: plain.meta.get(key) for key in KEYS} == dates
