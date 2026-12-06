"""A window-only search needs a page date. Deep ranking and normal scrapes need the page."""

import asyncio
from datetime import UTC, datetime
from threading import Event

import httpx
import pytest

from hearth.config import SearchSettings, Settings
from hearth.engine import Engine
from hearth.engine.http_first import controller
from hearth.models import Document, SearchOptions, SearchResponse
from hearth.ports import Admission
from hearth.search.client import SearxngClient
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, PROSE, Site, trust
from tests.unit.engine.test_http_first_shell import PEN_PATH, SHELL
from tests.unit.engine.test_http_first_stand_in import Cache


async def search(
    engine: Engine, url: str, *, deep: bool = False, allowance: float = 10.0
) -> SearchResponse:
    def listing(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": []})
        return httpx.Response(200, json={"results": [{"url": url, "title": "Release notice"}]})

    client = SearxngClient(
        SearchSettings(deep_timeout_s=allowance),
        engine=engine,
        transport=httpx.MockTransport(listing),
    )
    try:
        return await client.search(
            "release", SearchOptions(engines="one", time_range="week", deep=deep)
        )
    finally:
        await client.close()


def dated(stamp: str, *, label: str = "Published") -> str:
    return ARTICLE.replace(PROSE, f"<p>{label}: {stamp}</p>{PROSE}")


def metadata(html: str, stamp: str, field: str = "published_time") -> str:
    return html.replace("</head>", f'<meta property="article:{field}" content="{stamp}"></head>')


@pytest.mark.parametrize(
    ("label", "field"), [("Published", "published_time"), ("Updated", "modified_time")]
)
async def test_publication_in_the_html_answers_only_the_date_check(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    field: str,
) -> None:
    day = datetime.now(UTC).date().isoformat()
    site = Site(
        monkeypatch,
        lambda _: httpx.Response(200, html=metadata(dated(day, label=label), day, field)),
    )
    cache = Cache()
    async with Engine(Settings(), gate=SchemeGate(), cache=cache, passes=None) as engine:
        reply = await search(engine, HOST + "/release")
        result = reply.results[0]
        if label == "Published":
            assert result.published == day
        else:
            assert result.snippet.endswith(f"Page dates: Updated: {day}")
        assert site.events == ["plain"]
        assert not cache.written
        assert not (await engine.http_first.store.get(HOST)).trusted
        await search(engine, HOST + "/deep", deep=True)
        assert site.events == ["plain", "render", "rendered"]


@pytest.mark.parametrize(
    "html",
    [
        pytest.param(ARTICLE, id="undated"),
        pytest.param(dated("2020-01-10", label="Effective"), id="effective"),
        pytest.param(metadata(dated("2020-01-10").replace(PROSE, ""), "2020-01-10"), id="thin"),
        pytest.param(metadata(dated("2020"), "2020"), id="year"),
        pytest.param(
            dated("2020-01-10")
            .replace("<p>Published", '<p class="old">Published')
            .replace("</head>", "<style>.old { display: none }</style></head>"),
            id="hidden",
        ),
        pytest.param(metadata(dated("2020-01-10"), "2020-03-01"), id="disagrees"),
        pytest.param(
            metadata(
                dated("2020-01-10")
                .replace(
                    "<p>Published: 2020-01-10</p>",
                    '<p class="old">Published: 2020-01-10</p><p>Published: 2020-03-01</p>',
                )
                .replace("</head>", "<style>.old {display:none}</style></head>"),
                "2020-01-10",
            ),
            id="competing",
        ),
    ],
)
async def test_html_without_a_readable_page_dateline_still_renders(
    monkeypatch: pytest.MonkeyPatch, html: str
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=html))
    day = datetime.now(UTC).date().isoformat()
    site.browser_html = dated(day)
    async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
        reply = await search(engine, HOST + "/release")
    assert [result.published for result in reply.results] == [day]
    assert site.events == ["plain", "render", "rendered"]


class BrowserOnly(SchemeGate):
    async def allows(self, url: str) -> Admission:
        return Admission(allowed=True, retry_on_block=not url.endswith("/ordinary-only"))


async def test_redirect_checks_the_new_hosts_retry_permission_before_requesting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = HOST + "/ordinary-only"
    site = Site(monkeypatch, lambda _: httpx.Response(302, headers={"location": other}))
    async with Engine(Settings(), gate=BrowserOnly(), passes=None) as engine:
        await search(engine, HOST + "/release")
        await search(engine, other)
    assert site.requests == [HOST + "/release"]
    assert site.renders == [HOST + "/release", other]


@pytest.mark.slow
async def test_slow_plain_request_leaves_time_for_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.gate = asyncio.Event()
    site.browser_html = dated("2020-01-10")
    async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
        reply = await search(engine, HOST + "/slow", allowance=2)
    assert not reply.results
    assert site.events == ["plain", "plain cancelled", "render", "rendered"]


@pytest.mark.slow
async def test_plain_read_falls_back_after_a_quarter_of_the_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = "2020-01-10"
    today = datetime.now(UTC).date().isoformat()
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=metadata(dated(old), old)))
    site.browser_html = dated(today)
    site.gate = asyncio.Event()
    async with (
        Engine(Settings(), gate=SchemeGate(), passes=None) as engine,
        asyncio.TaskGroup() as tasks,
    ):
        reading = tasks.create_task(search(engine, HOST + "/release", allowance=4))
        async with asyncio.timeout(4):
            await site.asked.wait()
        # Release the dated HTML between the one-second quarter and the two-second half.
        await asyncio.sleep(1.5)
        site.gate.set()
    assert [result.published for result in reading.result().results] == [today]
    assert site.events == ["plain", "plain cancelled", "render", "rendered"]


async def test_date_probe_preserves_an_ordinary_hosts_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SHELL))
    async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        before = await engine.http_first.store.get(HOST)
        await search(engine, HOST + PEN_PATH)
        assert (await engine.http_first.store.get(HOST)) == before
        assert site.events == ["plain", "render", "rendered"]


async def test_date_refusal_is_remembered_for_the_responding_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = "https://other.example-forum.com/article"

    def serve(request: httpx.Request) -> httpx.Response:
        if str(request.url) == HOST + "/moved":
            return httpx.Response(302, headers={"location": other})
        if str(request.url) == other:
            return httpx.Response(403)
        return httpx.Response(200, html=ARTICLE)

    site = Site(monkeypatch, serve)
    async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
        await search(engine, other)
        await search(engine, HOST + "/moved")
        await search(engine, other)
        await search(engine, HOST + "/next")
        assert not engine.http_first.refusals.recent(other)
    assert site.requests == [other, HOST + "/moved", HOST + "/next"]


@pytest.mark.slow
async def test_slow_date_validation_leaves_time_for_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()

    def slow_check(document: Document) -> bool:
        release.wait(1.5)
        return True

    monkeypatch.setattr(controller, "has_page_dateline", slow_check)
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=ARTICLE))
    site.browser_html = dated("2020-01-10")
    try:
        async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
            reply = await search(engine, HOST + "/slow", allowance=2)
        assert not reply.results
        assert site.events == ["plain", "render", "rendered"]
    finally:
        release.set()
