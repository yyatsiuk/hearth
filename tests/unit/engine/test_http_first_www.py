"""A host and its `www.` twin are one site for the plain reading; any other host is not."""

import asyncio
from datetime import datetime

import httpx
import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeout

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.http_first.record import same_site_host
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.support.platform import SLOW_MACHINE
from tests.unit.engine.test_http_first_router import ARTICLE, ON, Site, browser_document

BARE, WWW = "https://example-forum.com", "https://www.example-forum.com"
ELSEWHERE = ("https://shop.example-forum.com", "https://another-forum.com")
TWINS = pytest.mark.parametrize(("asked", "landed"), [(BARE, WWW), (WWW, BARE)])


def _redirecting(monkeypatch: pytest.MonkeyPatch, asked: str, landed: str) -> Site:
    """Both the plain request and Chrome end on `landed`."""

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == httpx.URL(asked).host:
            return httpx.Response(301, headers={"location": landed + request.url.path})
        return httpx.Response(200, html=ARTICLE)

    site = Site(monkeypatch, serve)
    site.result = browser_document(asked + "/one").model_copy(update={"final_url": landed + "/one"})
    return site


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        (BARE, WWW, True),
        (WWW + "/a", BARE + "/b", True),
        ("http://EXAMPLE-forum.com.", WWW, True),
        (BARE, BARE, True),
        (BARE + ":8080", WWW + ":8080", True),
        (BARE + ":8080", WWW, False),
        *((BARE, other, False) for other in ELSEWHERE),
        (WWW, ELSEWHERE[0], False),
        (BARE, "https://www.shop.example-forum.com", False),
        (BARE, "https://www2.example-forum.com", False),
    ],
)
def test_only_a_leading_www_is_ignored(one: str, other: str, same: bool) -> None:
    assert same_site_host(one, other) is same and same_site_host(other, one) is same


@TWINS
async def test_a_page_that_lands_on_the_www_twin_is_compared_under_the_asked_name(
    monkeypatch: pytest.MonkeyPatch, asked: str, landed: str
) -> None:
    _redirecting(monkeypatch, asked, landed)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        for _ in range(engine.settings.http_first.agreements):
            await engine.scrape(asked + "/one", ScrapeOptions(fresh=True))
            await engine.http_first.drain()
        assert (await engine.http_first.store.get(asked)).trusted
        assert (await engine.http_first.store.get(landed)).streak == 0
        served = await engine.scrape(asked + "/one", ScrapeOptions(fresh=True))
    assert served.meta["html_source"] == "http_first" and served.final_url == landed + "/one"


@TWINS
async def test_a_rescue_may_answer_from_the_www_twin(
    monkeypatch: pytest.MonkeyPatch, asked: str, landed: str
) -> None:
    site = _redirecting(monkeypatch, asked, landed)
    site.delay, site.fail = 0.3 * SLOW_MACHINE, PlaywrightTimeout("Timeout 15000ms exceeded.")
    settings = Settings(http_first={"enabled": True}, http_rescue={"after_s": 0.05})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        document = await engine.scrape(asked + "/one", ScrapeOptions(fresh=True))
    assert document.ok and document.meta["html_source"] == "http_rescue"


@pytest.mark.parametrize("landed", ELSEWHERE)
async def test_another_host_is_still_no_plain_reading_of_the_page(
    monkeypatch: pytest.MonkeyPatch, landed: str
) -> None:
    site = _redirecting(monkeypatch, BARE, landed)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        plain = await engine.http_first._plain(
            BARE + "/one", ScrapeOptions(), asyncio.get_running_loop().time() + 60
        )
        assert plain.document is None and plain.reason == "other_host"
        site.requests.clear()
        await engine.scrape(BARE + "/one", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
        assert site.requests == []  # Chrome's reading is not one of the asked host's pages
        assert (await engine.http_first.store.get(BARE)).streak == 0


async def test_a_twin_the_person_holds_a_pass_for_stays_with_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _redirecting(monkeypatch, BARE, WWW)

    async def newer_than(url: str, when: datetime) -> bool:
        return httpx.URL(url).host.startswith("www.")

    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        monkeypatch.setattr(engine.http_first.passes, "newer_than", newer_than)
        assert await engine.http_first.eligible(BARE + "/one", ScrapeOptions())
        plain = await engine.http_first._plain(
            BARE + "/one", ScrapeOptions(), asyncio.get_running_loop().time() + 60
        )
    assert plain.document is None and plain.reason == "other_host"
