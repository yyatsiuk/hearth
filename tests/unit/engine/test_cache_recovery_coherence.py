"""A fresh read supersedes what the other browser-recovery setting cached for the same page.

The cache keeps reads with and without browser recovery apart, because recovery changes what a
blocked page answers. It cannot change a page that read fine or that is plainly gone, so those
two answers are one and the same entry for every caller (docs/DESIGN.md section 5).
"""

from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate

URL = "https://example.org/version.txt"


class Site:
    """Counts requests; answers "version N", then a 404 once `gone_after` requests were served."""

    def __init__(self, gone_after: int | None = None) -> None:
        self.requests = 0
        self.gone_after = gone_after

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.gone_after is not None and self.requests > self.gone_after:
            return httpx.Response(404, text="Gone", headers={"content-type": "text/plain"})
        return httpx.Response(
            200,
            text=f"The current version number is {self.requests}.",
            headers={"content-type": "text/plain"},
        )


def read(recovery: bool, *, fresh: bool = False) -> ScrapeOptions:
    return ScrapeOptions(fallback=False, browser_recovery=recovery, fresh=fresh)


@pytest.mark.parametrize("first_recovery", [False, True], ids=["off_then_on", "on_then_off"])
async def test_a_fresh_read_replaces_the_copy_the_other_recovery_setting_kept(
    tmp_path: Path, first_recovery: bool
) -> None:
    site = Site()
    gate = SchemeGate()
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(
        cache=cache, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(site))
    ) as engine:
        first = await engine.scrape(URL, read(first_recovery))
        fresh = await engine.scrape(URL, read(not first_recovery, fresh=True))
        # Whichever way it is asked now, version 1 is no longer an answer.
        after = [
            await engine.scrape(URL, read(first_recovery)),
            await engine.scrape(URL, read(not first_recovery)),
        ]
    assert "version number is 1." in first.markdown and "version number is 2." in fresh.markdown
    latest = site.requests
    assert all(f"version number is {latest}." in document.markdown for document in after)
    assert after[0].markdown == after[1].markdown
    # A read with recovery on uses the copy kept without it; the other way the site is asked again.
    assert latest == (2 if first_recovery else 3)


@pytest.mark.parametrize("first_recovery", [False, True], ids=["off_then_on", "on_then_off"])
async def test_a_fresh_404_replaces_the_copy_the_other_recovery_setting_kept(
    tmp_path: Path, first_recovery: bool
) -> None:
    site = Site(gone_after=1)
    gate = SchemeGate()
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(
        cache=cache, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(site))
    ) as engine:
        assert (await engine.scrape(URL, read(first_recovery))).ok
        gone = await engine.scrape(URL, read(not first_recovery, fresh=True))
        after = [
            await engine.scrape(URL, read(first_recovery)),
            await engine.scrape(URL, read(not first_recovery)),
        ]
    assert gone.http_status == 404
    assert [document.http_status for document in after] == [404, 404]
    assert not any(document.ok for document in after)
    assert site.requests == (2 if first_recovery else 3)
