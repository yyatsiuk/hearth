"""Cache-Control on rendered HTML applies to simultaneous and later reads alike."""

import asyncio

import pytest
from tests.support.probe_site import serve

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("store", [False, True])
async def test_only_cacheable_rendered_pages_are_shared_and_replayed(store: bool) -> None:
    with serve() as origin:
        path = "/notice"
        origin.html[path] = (
            "<main><h1>Park hours</h1><p>Gates close at 8 PM.</p>"
            "<p>Rangers monitor visitor numbers by counting arrivals at the gate. "
            "The daily log also records every group arriving on the shuttle bus "
            "and the bicycles parked at the river entrance. On weekends, groups should "
            "reserve their passes online and bring a copy of their permit to present "
            "to a ranger when entering the park. The main lot fills up by noon.</p></main>"
        )
        origin.headers[path] = {"Cache-Control": "private" if store else "private, No-Store"}
        url = origin.url(path, host="127.0.0.1")
        settings = Settings(http_first={"enabled": False}, browser={"mode": "headless"})
        async with Engine(settings) as engine:
            docs = await asyncio.gather(*(engine.scrape(url, ScrapeOptions()) for _ in range(2)))
            origin.html[path] = origin.html[path].replace("8 PM", "9 PM")
            later = await engine.scrape(url, ScrapeOptions())
        assert all(doc.ok and "8 PM" in doc.markdown for doc in docs)
        assert later.ok and ("8 PM" if store else "9 PM") in later.markdown
        assert len(origin.timestamps(path)) == (1 if store else 3)
        assert sum(doc.cached for doc in (*docs, later)) == (2 if store else 0)
