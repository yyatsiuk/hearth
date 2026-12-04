"""An endpoint that said it is out of quota is not asked again until its cool-down ends."""

import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate

QUESTIONS = (
    "https://stackoverflow.com/questions/101/first",
    "https://stackoverflow.com/questions/202/second",
)
ISSUES = ("https://github.com/owner/project/issues/7", "https://github.com/owner/project/issues/8")
BLOB = "https://github.com/owner/project/blob/main/src/tool.py"
RAW = "https://raw.githubusercontent.com/owner/project/main/src/tool.py"
THROTTLED = {
    "error_id": 502,
    "error_message": "too many requests from this IP, more requests available in 82847 seconds",
    "error_name": "throttle_violation",
}
GITHUB_LIMITED = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "0"}
CHALLENGE = BlockInfo(kind="challenge", evidence="Just a moment", suggestion="Use a browser")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.wall = 1_800_000_000.0

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds


class Api:
    """Counts requests per host and refuses hosts the adapter has no reason to ask."""

    def __init__(self, hosts: set[str], respond: Callable[[httpx.Request], httpx.Response]):
        self.hosts, self.respond = hosts, respond
        self.requests: Counter[str] = Counter()

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.host in self.hosts, request.url
            self.requests[request.url.host] += 1
            return self.respond(request)

        return httpx.MockTransport(handler)


class FakeBrowser:
    def __init__(self, pages: tuple[str, ...], document: Document) -> None:
        self.pages, self.document = pages, document
        self.calls: list[str] = []

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        assert url in self.pages, f"browser asked for {url}"
        assert deadline > 0
        self.calls.append(url)
        return ScrapeResult(self.document.model_copy(update={"url": url, "final_url": url}))


def _page(status: str = "ok", block: BlockInfo | None = None) -> Document:
    return Document(
        url=QUESTIONS[0],
        final_url=QUESTIONS[0],
        status=status,  # type: ignore[arg-type]
        markdown="The question and every answer, read from the page. " * 20,
        tier="browser",
        fetched_at=datetime.now(UTC),
        block=block,
    )


async def _engine(
    monkeypatch: pytest.MonkeyPatch, api: Api, browser: FakeBrowser, clock: Clock
) -> Engine:
    engine = Engine(cache=NullCache(), gate=SchemeGate())
    await engine.direct.close()
    engine.direct = DirectClient(engine.gate, transport=api.transport())
    engine.endpoints = EndpointCooldown(clock=lambda: clock.now, wall=lambda: clock.wall)
    install_browser_read(monkeypatch, engine, browser)
    return engine


def _throttled_stack(_: httpx.Request) -> httpx.Response:
    return httpx.Response(400, json=THROTTLED)


async def test_rate_limited_api_is_not_asked_for_the_next_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = Api({"api.stackexchange.com"}, _throttled_stack)
    browser = FakeBrowser(QUESTIONS, _page())
    async with await _engine(monkeypatch, api, browser, Clock()) as engine:
        first = await engine.scrape(QUESTIONS[0])
        second = await engine.scrape(QUESTIONS[1])
    assert api.requests["api.stackexchange.com"] == 1
    assert browser.calls == list(QUESTIONS)
    for document in (first, second):
        assert document.status == "ok" and document.tier == "browser"
        assert "site_api_unavailable" not in document.diagnostics.warnings


async def test_api_is_asked_again_after_the_cool_down(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Api({"api.stackexchange.com"}, _throttled_stack)
    browser = FakeBrowser(QUESTIONS, _page())
    clock = Clock()
    async with await _engine(monkeypatch, api, browser, clock) as engine:
        await engine.scrape(QUESTIONS[0])
        clock.advance(3599)
        await engine.scrape(QUESTIONS[1])
        assert api.requests["api.stackexchange.com"] == 1
        clock.advance(1)
        await engine.scrape(QUESTIONS[1])
    assert api.requests["api.stackexchange.com"] == 2


async def test_not_found_does_not_start_a_cool_down(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Api({"api.github.com"}, lambda _: httpx.Response(404, json={"message": "Not Found"}))
    browser = FakeBrowser(ISSUES, _page())
    async with await _engine(monkeypatch, api, browser, Clock()) as engine:
        first = await engine.scrape(ISSUES[0])
        second = await engine.scrape(ISSUES[1])
    assert api.requests["api.github.com"] == 2
    assert browser.calls == []
    assert first.status == second.status == "not_found"


async def test_cooling_github_api_does_not_stop_raw_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def tool() -> int:\n    return 42\n"

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "raw.githubusercontent.com":
            assert str(request.url) == RAW
            return httpx.Response(200, content=source, headers={"content-type": "text/plain"})
        return httpx.Response(403, headers=GITHUB_LIMITED, json={"message": "limit"})

    api = Api({"api.github.com", "raw.githubusercontent.com"}, respond)
    browser = FakeBrowser(ISSUES, _page())
    async with await _engine(monkeypatch, api, browser, Clock()) as engine:
        await engine.scrape(ISSUES[0])
        await engine.scrape(ISSUES[1])
        blob = await engine.scrape(BLOB)
    assert api.requests == Counter({"api.github.com": 1, "raw.githubusercontent.com": 1})
    assert blob.status == "ok" and blob.tier == "adapter"
    assert "return 42" in blob.markdown


def _resource(status: int, headers: dict[str, str], body: bytes = b"{}") -> RawResource:
    url = "https://api.example.com/v1/thing"
    return RawResource(url, url, status, headers, body, datetime.now(UTC))


@pytest.mark.parametrize(
    ("resource", "seconds"),
    [
        (_resource(429, {"retry-after": "120"}), 120),
        (_resource(429, {"retry-after": "86400"}), 3600),
        (_resource(429, {}), 600),
        (_resource(403, {**GITHUB_LIMITED, "x-ratelimit-reset": str(1_800_000_000 + 900)}), 900),
        (_resource(403, {**GITHUB_LIMITED, "x-ratelimit-reset": str(1_800_900_000)}), 3600),
        (_resource(403, {"retry-after": "60"}), 60),
        (_resource(400, {}, json.dumps(THROTTLED).encode()), 3600),
        (_resource(400, {}, json.dumps({**THROTTLED, "error_message": "slow down"}).encode()), 600),
        (
            _resource(
                400,
                {},
                json.dumps({**THROTTLED, "error_message": "available in 30 seconds"}).encode(),
            ),
            30,
        ),
        (_resource(400, {}, b'{"error_name":"bad_parameter","error_message":"site"}'), None),
        (_resource(403, {}, b'{"message":"Forbidden"}'), None),
        (_resource(404, {"retry-after": "60"}), None),
        (_resource(410, {"x-ratelimit-remaining": "0"}), None),
        (_resource(503, {}), None),
    ],
)
def test_server_hint_sets_the_length_capped_at_one_hour(
    resource: RawResource, seconds: int | None
) -> None:
    clock = Clock()
    cooldown = EndpointCooldown(clock=lambda: clock.now, wall=lambda: clock.wall)
    cooldown.answered(resource)
    if seconds is None:
        assert cooldown.remembered("api.example.com") is None
        return
    clock.advance(seconds - 1)
    assert cooldown.remembered("api.example.com") is resource
    clock.advance(1)
    assert cooldown.remembered("api.example.com") is None


def test_one_slow_answer_does_not_switch_an_api_off() -> None:
    clock = Clock()
    cooldown = EndpointCooldown(clock=lambda: clock.now, wall=lambda: clock.wall)
    for _ in range(2):
        cooldown.timed_out("api.example.com", TimeoutError("slow"))
    cooldown.answered(_resource(200, {}))
    for _ in range(2):
        cooldown.timed_out("api.example.com", TimeoutError("slow"))
    assert cooldown.remembered("api.example.com") is None
    cooldown.timed_out("api.example.com", TimeoutError("slow"))
    assert isinstance(cooldown.remembered("api.example.com"), TimeoutError)
    clock.advance(600)
    assert cooldown.remembered("api.example.com") is None


async def test_cooling_api_and_unreadable_page_return_the_quota_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = Api({"api.github.com"}, lambda _: httpx.Response(403, headers=GITHUB_LIMITED, json={}))
    browser = FakeBrowser(ISSUES, _page("blocked", CHALLENGE))
    async with await _engine(monkeypatch, api, browser, Clock()) as engine:
        await engine.scrape(ISSUES[0])
        result = await engine.scrape(ISSUES[1])
    assert api.requests["api.github.com"] == 1
    assert browser.calls == list(ISSUES)
    assert result.url == ISSUES[1]
    assert result.status == "blocked" and result.tier == "adapter"
    assert result.http_status == 403
    assert result.block and result.block.kind == "rate_limited"
    assert "x-ratelimit-remaining: 0" in result.block.evidence


async def test_stack_quota_exhausted_error_cools_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    question = {
        "items": [{"question_id": 101, "title": "Q", "body": "<p>Q</p>"}],
        "has_more": False,
    }
    answers = {"items": [], "has_more": True, "quota_remaining": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answers if "/answers" in request.url.path else question)

    api = Api({"api.stackexchange.com"}, respond)
    browser = FakeBrowser(QUESTIONS, _page("blocked", CHALLENGE))
    async with await _engine(monkeypatch, api, browser, Clock()) as engine:
        await engine.scrape(QUESTIONS[0])
        second = await engine.scrape(QUESTIONS[1])
    assert api.requests["api.stackexchange.com"] == 2
    assert second.status == "error" and second.tier == "adapter"
    assert second.error and "quota exhausted" in second.error


async def test_three_timeouts_in_a_row_cool_the_endpoint() -> None:
    def hang(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    api = Api({"api.example.com"}, hang)
    clock = Clock()
    cooldown = EndpointCooldown(clock=lambda: clock.now, wall=lambda: clock.wall)

    async def no_browser(url: str) -> RawResource:
        raise AssertionError("No browser requests")

    async with DirectClient(SchemeGate(), transport=api.transport()) as direct:
        ctx = FetchContext(
            "https://example.com/", direct, SchemeGate(), no_browser, Settings(), 1e12, cooldown
        )
        for _ in range(4):
            with pytest.raises((httpx.TimeoutException, TimeoutError)):
                await ctx.fetch("https://api.example.com/v1/thing")
    assert api.requests["api.example.com"] == 3
