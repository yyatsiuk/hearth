import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from hearth.cleanup import finish_cleanup
from hearth.config import Settings
from hearth.egress.transport import RoutedTransport
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first import client as client_module
from hearth.engine.http_first.agreement import agreement
from hearth.engine.http_first.controller import EARN, KEEP, HTTPFirst, comparable
from hearth.engine.http_first.extract import read_plain
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.request_context import glance, request_scope
from tests.support.engine_defaults import SchemeGate

HOST = "https://docs.example-forum.com"
PROSE = "".join(
    f"<p>Step {i}. The operator drains the queue, checks the replica lag and only then "
    "promotes the standby, writing each decision into the change log.</p>"
    for i in range(8)
)
ARTICLE = (
    "<!doctype html><html><head><title>Failover</title></head><body>"
    f"<main><h1>Failover guide</h1>{PROSE}</main></body></html>"
)
OTHER = ARTICLE.replace(
    PROSE,
    "".join(
        f"<p>Note {i}. Our newsletter covers pricing updates, upcoming webinars and the "
        "careers page, and you can manage your subscription settings at any time.</p>"
        for i in range(8)
    ),
)
# One more line than the article: close to it, but short of what earns trust.
NEAR = ARTICLE.replace("</main>", "<p>See the weekly review notes.</p></main>")
ON = Settings(http_first={"enabled": True})
OFF = Settings(http_first={"enabled": False})


def browser_document(url: str, html: str = ARTICLE) -> Document:
    raw = RawResource(
        url, url, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    plain = read_plain(raw, ScrapeOptions())
    return plain.model_copy(update={"tier": "browser", "meta": {"lang": "en"}})


@pytest.mark.parametrize("warning", ["incomplete: the list has not loaded", "hidden_text"])
def test_incomplete_browser_capture_is_not_a_reference_for_http_first(warning: str) -> None:
    document = browser_document(HOST + "/article")
    assert comparable(document, document.url)
    diagnostics = document.diagnostics.model_copy(update={"warnings": (warning,)})
    assert not comparable(document.model_copy(update={"diagnostics": diagnostics}), document.url)


class Site:
    """A fake origin for plain requests and a fake browser, recording both."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        serve: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> None:
        self.requests: list[str] = []
        self.renders: list[str] = []
        self.events: list[str] = []  # both sides in the order they happened
        self.asked = asyncio.Event()  # set when the first plain request arrives
        self.browser_html = ARTICLE
        self.serve = serve or (lambda _: httpx.Response(200, html=ARTICLE))
        self.gate: asyncio.Event | None = None
        self.delay = 0.0  # the browser read takes this long
        self.hold: asyncio.Event | None = None  # and then hangs until this is set
        self.fail: BaseException | None = None  # and then raises this
        self.result: Document | None = None  # or returns this instead of the article

        async def receive(transport: RoutedTransport, request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            self.events.append("plain")
            self.asked.set()
            assert request.headers["user-agent"].startswith("hearth/")
            assert "cookie" not in request.headers
            try:
                if self.gate is not None:
                    await self.gate.wait()
            except asyncio.CancelledError:
                self.events.append("plain cancelled")
                raise
            return self.serve(request)

        async def browser(
            reader: BrowserReader, url: str, options: ScrapeOptions, deadline: float, **_: object
        ) -> ScrapeResult:
            self.renders.append(url)
            self.events.append("render")
            try:
                await asyncio.sleep(self.delay)
                if self.hold is not None:
                    await self.hold.wait()
            except asyncio.CancelledError:
                self.events.append("render cancelled")
                # A real read closes its page here, shielded from further cancellation.
                await finish_cleanup(self._close_page())
                raise
            if self.fail is not None:
                raise self.fail
            self.events.append("rendered")
            return ScrapeResult(self.result or browser_document(url, self.browser_html))

        monkeypatch.setattr(RoutedTransport, "handle_async_request", receive)
        monkeypatch.setattr(BrowserReader, "read", browser)

    async def _close_page(self) -> None:
        await asyncio.sleep(0.05)
        self.events.append("page closed")


async def read(engine: Engine, path: str, options: ScrapeOptions | None = None) -> Document:
    document = await engine.scrape(HOST + path, options or ScrapeOptions(fresh=True))
    await engine.http_first.drain()
    return document


async def trust(engine: Engine) -> None:
    agreements = engine.settings.http_first.agreements
    for _ in range(agreements):
        await engine.http_first.store.compared(HOST + "/seed", True, agreements)


async def test_switched_off_no_plain_request_and_the_reply_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    fixed = browser_document(HOST + "/a")

    async def browser(reader: BrowserReader, url: str, *_: object, **__: object) -> ScrapeResult:
        return ScrapeResult(fixed)

    monkeypatch.setattr(BrowserReader, "read", browser)
    async with Engine(OFF, gate=SchemeGate(), passes=None) as engine:
        today = await read(engine, "/a")
        assert not engine.http_first._tasks
        assert not (await engine.http_first.store.get(HOST)).streak

    async def without(
        self: HTTPFirst,
        url: str,
        options: object,
        deadline: float,
        browser: Callable,
        served: object,
    ) -> object:  # type: ignore[type-arg]
        return await browser()

    monkeypatch.setattr(HTTPFirst, "read", without)
    async with Engine(OFF, gate=SchemeGate(), passes=None) as engine:
        before = await read(engine, "/a")
    assert site.requests == []

    def stable(document: Document) -> str:
        timed = document.diagnostics.model_copy(update={"total_ms": 0})
        meta = {k: v for k, v in document.meta.items() if k != "read_steps"}
        return document.model_copy(update={"diagnostics": timed, "meta": meta}).model_dump_json()

    assert stable(today) == stable(before)


async def test_a_host_earns_trust_then_its_pages_are_served_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        first = await read(engine, "/one")
        assert first.tier == "browser" and site.renders == [HOST + "/one"]
        assert site.requests == [HOST + "/one"]  # the background comparison
        assert (await engine.http_first.store.get(HOST)).streak == 1
        await read(engine, "/two")
        record = await engine.http_first.store.get(HOST)
        assert record.streak == 2 and not record.trusted
        await read(engine, "/three")
        assert (await engine.http_first.store.get(HOST)).trusted
        served = await read(engine, "/four")
    assert site.renders == [HOST + "/one", HOST + "/two", HOST + "/three"]
    assert site.requests[-1] == HOST + "/four"
    assert served.ok and served.tier == "direct" and served.meta["html_source"] == "http_first"
    assert "promotes the standby" in served.markdown
    assert served.diagnostics.navigation_ms is not None


async def test_a_disagreeing_comparison_keeps_the_host_on_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=OTHER))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        for path in ("/one", "/two", "/three"):
            assert (await read(engine, path)).tier == "browser"
        record = await engine.http_first.store.get(HOST)
    assert not record.trusted and record.streak == 0
    assert len(site.renders) == 3 and len(site.requests) == 3


def _shell(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, html="<html><body><div id='app'></div></body></html>")


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("read timed out", request=request)


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    "serve",
    [
        lambda _: httpx.Response(403, html=ARTICLE),
        lambda _: httpx.Response(429, headers={"retry-after": "60"}, html=ARTICLE),
        lambda _: httpx.Response(503, html=ARTICLE),
        lambda _: httpx.Response(200, json={"article": True}),
        lambda _: httpx.Response(200, headers={"cf-mitigated": "challenge"}, html=ARTICLE),
        lambda _: httpx.Response(301, headers={"location": "https://login.example-forum.com/"}),
        _shell,
    ],
    ids=[
        "403",
        "429",
        "503",
        "json",
        "challenge",
        "other-host",
        "shell",
    ],
)
async def test_a_trusted_host_whose_answer_is_not_its_page_must_earn_trust_again(
    monkeypatch: pytest.MonkeyPatch, serve: Callable[[httpx.Request], httpx.Response]
) -> None:
    site = Site(monkeypatch, serve)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/page")
        record = await engine.http_first.store.get(HOST)
    assert document.ok and document.tier == "browser"
    assert document.markdown == browser_document(HOST + "/page").markdown
    assert site.renders == [HOST + "/page"]
    # The browser read what plain HTTP could not; the host must earn trust again.
    assert not record.trusted and record.streak == 0


def _too_large(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, html=ARTICLE + "<!--" + "x" * 5000 + "-->")


@pytest.mark.parametrize("serve", [_timeout, _refused], ids=["timeout", "refused"])
async def test_a_trusted_host_that_does_not_answer_is_one_agreement_from_trust(
    monkeypatch: pytest.MonkeyPatch, serve: Callable[[httpx.Request], httpx.Response]
) -> None:
    site = Site(monkeypatch, serve)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert (await read(engine, "/a")).tier == "browser"
        # The next read does not wait for the plain request again.
        assert not (await engine.http_first.store.get(HOST)).trusted
        site.serve = lambda _: httpx.Response(200, html=ARTICLE)
        assert (await read(engine, "/b")).tier == "browser"  # and its comparison agrees
        assert (await read(engine, "/c")).tier == "direct"
    assert site.renders == [HOST + "/a", HOST + "/b"]


async def test_one_page_over_the_size_limit_leaves_trust_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client_module, "HTML_CAP", 4096)
    site = Site(monkeypatch, _too_large)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert (await read(engine, "/long")).tier == "browser"
        site.serve = lambda _: httpx.Response(200, html=ARTICLE)
        assert (await read(engine, "/short")).tier == "direct"
    assert site.renders == [HOST + "/long"]


@pytest.mark.parametrize(
    "serve", [_timeout, _refused, _too_large], ids=["timeout", "refused", "too-large"]
)
async def test_a_comparison_without_a_plain_reading_keeps_the_agreements_so_far(
    monkeypatch: pytest.MonkeyPatch, serve: Callable[[httpx.Request], httpx.Response]
) -> None:
    monkeypatch.setattr(client_module, "HTML_CAP", 4096)
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await read(engine, "/a")
        await read(engine, "/b")
        site.serve = serve
        await read(engine, "/c")
        assert (await engine.http_first.store.get(HOST)).streak == 2
        site.serve = lambda _: httpx.Response(200, html=ARTICLE)
        await read(engine, "/d")
        assert (await engine.http_first.store.get(HOST)).trusted


async def test_a_page_the_browser_cannot_read_either_leaves_trust_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(404, html="<h1>Not found</h1>"))
    site.browser_html = "<html><head><title>404 Not Found</title></head><body></body></html>"
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/missing")
        assert document.status == "not_found"
        assert (await engine.http_first.store.get(HOST)).trusted


async def test_spot_checks_demote_a_host_whose_page_now_differs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    settings = Settings(http_first={"enabled": True, "spot_check_every": 2})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert (await read(engine, "/a")).tier == "direct"
        assert site.renders == []
        site.browser_html = OTHER  # what Chrome shows has drifted from the markup
        assert (await read(engine, "/b")).tier == "direct"
        assert site.renders == [HOST + "/b"]  # the second served read was spot-checked
        assert not (await engine.http_first.store.get(HOST)).trusted
        assert (await read(engine, "/c")).tier == "browser"


async def test_a_spot_check_that_agrees_keeps_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch)
    settings = Settings(http_first={"enabled": True, "spot_check_every": 1})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert (await read(engine, "/a")).tier == "direct"
        record = await engine.http_first.store.get(HOST)
    assert site.renders == [HOST + "/a"] and record.trusted
    assert record.streak == settings.http_first.agreements + 1


def _near_score() -> float:
    article = browser_document(HOST + "/a").markdown
    return agreement(article, browser_document(HOST + "/a", NEAR).markdown).score


async def test_a_near_agreement_does_not_earn_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    assert KEEP <= _near_score() < EARN
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=NEAR))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        for path in ("/one", "/two", "/three", "/four"):
            assert (await read(engine, path)).tier == "browser"
        record = await engine.http_first.store.get(HOST)
    assert not record.trusted and record.streak == 0 and len(site.requests) == 4


async def test_a_near_agreement_keeps_trust_at_a_spot_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert KEEP <= _near_score() < EARN
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=NEAR))
    settings = Settings(http_first={"enabled": True, "spot_check_every": 1})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert (await read(engine, "/a")).tier == "direct"
        assert site.renders == [HOST + "/a"]  # spot-checked against the browser's article
        assert (await engine.http_first.store.get(HOST)).trusted


async def test_browser_http_false_forces_the_browser_and_skips_a_cached_plain_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        served = await read(engine, "/a", ScrapeOptions())
        assert served.tier == "direct"
        assert (await read(engine, "/a", ScrapeOptions())).cached
        forced = await read(engine, "/a", ScrapeOptions(browser_http=False))
    assert forced.tier == "browser" and not forced.cached
    assert site.renders == [HOST + "/a"] and site.requests == [HOST + "/a"]


async def test_crawls_glances_and_rendering_options_never_ask_over_plain_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        with request_scope("crawl"):
            await read(engine, "/crawl")
        with request_scope("eval"):
            await read(engine, "/eval")
        with glance():
            await read(engine, "/glance")
        await read(engine, "/full", ScrapeOptions(fresh=True, mode="full"))
        await read(engine, "/shots", ScrapeOptions(fresh=True, screenshots=True))
        await read(engine, "/frag#part", ScrapeOptions(fresh=True))
        await read(engine, "/notes.txt", ScrapeOptions(fresh=True))
    # The text URL is the direct tier's own file read; its HTML answer is then rendered.
    assert len(site.renders) == 7
    assert site.requests == [HOST + "/notes.txt"]


async def test_a_failing_comparison_never_affects_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:

        async def broken(*_: object) -> None:
            raise RuntimeError("record store exploded")

        monkeypatch.setattr(engine.http_first.store, "compared", broken)
        document = await read(engine, "/a")
    assert document.ok and document.tier == "browser"


async def test_one_comparison_per_host_and_close_cancels_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.gate = asyncio.Event()  # the origin never answers until released
    engine = Engine(ON, gate=SchemeGate(), passes=None)
    try:
        for path in ("/a", "/b", "/c"):
            assert (await engine.scrape(HOST + path, ScrapeOptions(fresh=True))).tier == "browser"
        await asyncio.sleep(0.05)
        assert site.requests == [HOST + "/a"]
        assert len(engine.http_first._tasks) == 1
        task = next(iter(engine.http_first._tasks.values()))
    finally:
        await engine.close()
    assert task.cancelled() and not engine.http_first._tasks
    assert not (await engine.http_first.store.get(HOST)).streak


async def test_the_header_says_the_page_was_read_over_plain_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        served = await read(engine, "/a", ScrapeOptions())
        cached = await read(engine, "/a", ScrapeOptions())
        rendered = await read(engine, "/b", ScrapeOptions(browser_http=False))
    for document in (served, cached):
        header = render_header(document)
        assert "html via plain HTTP" in header
        assert "Read over plain HTTP, not rendered in Chrome" in header
        assert "browser_http=false" in header
    assert cached.cached and render_header(cached).startswith("Cached · ")
    assert "plain HTTP" not in render_header(rendered)


def test_the_setting_is_not_part_of_the_policy_fingerprint() -> None:
    # A running session must keep its daemon when the section is switched (AGENTS.md traps).
    switched = Settings(
        http_first={"enabled": True, "agreements": 5, "timeout_s": 3}, http_rescue={"after_s": 0}
    )
    assert switched.policy_hash == Settings().policy_hash
    assert not {"http_first", "http_rescue"} & set(Settings().policy_inputs())


async def test_a_due_spot_check_waits_while_the_host_is_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    settings = Settings(http_first={"enabled": True, "spot_check_every": 1})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        busy = asyncio.Event()

        async def hold() -> None:
            await busy.wait()

        engine.http_first._spawn(HOST + "/other", hold())
        assert (await engine.scrape(HOST + "/a", ScrapeOptions(fresh=True))).tier == "direct"
        assert site.renders == []  # the host was busy: no spot check started
        assert (await engine.http_first.store.get(HOST)).since_check == 1
        busy.set()
        await engine.http_first.drain()
        await read(engine, "/b")
    assert site.renders == [HOST + "/b"]  # the next read found room and ran the due check


async def test_drain_ends_when_work_finished_just_before_it_was_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-11-19: about one run of this file in 25 never ended. Gathering work that has
    # already finished returns without a turn of the event loop, so the callbacks that take
    # finished work out of the table never ran and drain() span.
    from hearth.engine.http_first import controller  # noqa: PLC0415

    calls = 0
    gather = asyncio.gather

    def counted(*work: object, **options: object) -> object:
        nonlocal calls
        calls += 1
        assert calls < 50, "drain() spins without letting the event loop run"
        return gather(*work, **options)  # type: ignore[arg-type, call-overload]

    monkeypatch.setattr(controller.asyncio, "gather", counted)

    async def nothing() -> None:
        return None

    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        assert engine.http_first._spawn(HOST + "/a", nothing())
        # One turn of the loop: the work runs and finishes; its done callback is queued
        # behind this coroutine, so drain() starts with finished work still in the table.
        await asyncio.sleep(0)
        (task,) = engine.http_first._tasks.values()
        assert task.done()

        await engine.http_first.drain()

        assert not engine.http_first._tasks


async def test_after_a_refused_plain_request_the_hosts_next_pages_go_to_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(403, text="Forbidden"))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        first = await read(engine, "/one")
        second = await read(engine, "/two")
    assert first.tier == second.tier == "browser"
    assert site.renders == [HOST + "/one", HOST + "/two"]
    # Only the first page was asked over plain HTTP; the refusal is remembered.
    assert site.requests == [HOST + "/one"]
