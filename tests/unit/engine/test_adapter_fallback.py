"""An adapter endpoint that fails for its own reasons must not hide a page the browser reads."""

import asyncio
import base64
import time
from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.host_pause import HostCooldown
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate

ISSUE = "https://github.com/owner/project/issues/7"
RATE_LIMITED = {
    "x-ratelimit-limit": "60",
    "x-ratelimit-remaining": "0",
    "x-ratelimit-used": "60",
    "x-ratelimit-resource": "core",
}


def _api(respond: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        # The adapter must only ask the GitHub API; anything else is a routing bug.
        assert request.url.host == "api.github.com", request.url
        return respond(request)

    return httpx.MockTransport(handler)


class FakeBrowser:
    """Records page reads and refuses to be asked for anything but the original page."""

    def __init__(self, document: Document | None = None) -> None:
        self.document = document
        self.calls: list[str] = []

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        assert url == ISSUE, f"browser asked for {url}"
        assert deadline > 0
        self.calls.append(url)
        if self.document is None:
            raise AssertionError("browser must not be used")
        return ScrapeResult(self.document.model_copy(update={"url": url, "final_url": url}))


def _page(status: str, markdown: str = "", block: BlockInfo | None = None) -> Document:
    return Document(
        url=ISSUE,
        final_url=ISSUE,
        status=status,  # type: ignore[arg-type]
        markdown=markdown,
        tier="browser",
        fetched_at=datetime.now(UTC),
        block=block,
    )


async def _scrape(
    monkeypatch: pytest.MonkeyPatch,
    transport: httpx.MockTransport,
    browser: FakeBrowser,
    url: str = ISSUE,
) -> Document:
    gate = SchemeGate()
    async with Engine(
        cache=NullCache(), gate=gate, direct=DirectClient(gate, transport=transport)
    ) as engine:
        install_browser_read(monkeypatch, engine, browser)
        return await engine.scrape(url)


@pytest.mark.parametrize(
    "transport",
    [
        _api(lambda _: httpx.Response(403, headers=RATE_LIMITED, json={"message": "limit"})),
        _api(lambda _: httpx.Response(503, text="unavailable")),
        _api(lambda _: httpx.Response(200, text="not json")),
        _api(lambda request: (_ for _ in ()).throw(httpx.ConnectError("down", request=request))),
    ],
    ids=["rate_limited", "server_error", "invalid_payload", "network_error"],
)
async def test_endpoint_failure_falls_back_to_the_browser_page(
    transport: httpx.MockTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(_page("ok", "Issue title and the whole discussion " * 20))
    result = await _scrape(monkeypatch, transport, browser)
    assert browser.calls == [ISSUE]
    assert result.status == "ok" and result.tier == "browser"
    assert "whole discussion" in result.markdown
    assert "site_api_unavailable" not in result.diagnostics.warnings


async def test_api_field_query_distinguishes_missing_record_from_readable_prose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = FakeBrowser(_page("ok", "Issue discussion and some prose." * 15))
    result = await _scrape(monkeypatch, _api(lambda _: httpx.Response(503)), browser)
    assert "site_api_unavailable" not in render_document(result, query="issue discussion")
    assert "site_api_unavailable" in render_document(result, query="$.comments_url")


async def test_rate_limited_endpoint_and_blocked_browser_report_the_adapter_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _api(lambda _: httpx.Response(403, headers=RATE_LIMITED, json={"message": "x"}))
    challenge = BlockInfo(kind="challenge", evidence="Just a moment", suggestion="Use a browser")
    browser = FakeBrowser(_page("blocked", block=challenge))
    result = await _scrape(monkeypatch, transport, browser)
    assert browser.calls == [ISSUE]
    assert result.status == "blocked" and result.tier == "adapter"
    assert result.http_status == 403
    assert result.block and result.block.kind == "rate_limited"
    assert "x-ratelimit-remaining: 0" in result.block.evidence
    assert "site_api_unavailable" in result.diagnostics.warnings


async def test_browser_machinery_failure_reports_the_adapter_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _api(lambda _: httpx.Response(403, headers=RATE_LIMITED, json={"message": "x"}))

    async def broken(
        url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        raise RuntimeError("Chrome launch failed")

    gate = SchemeGate()
    async with Engine(
        cache=NullCache(), gate=gate, direct=DirectClient(gate, transport=transport)
    ) as engine:
        install_browser_read(monkeypatch, engine, broken)
        result = await engine.scrape(ISSUE)
    assert result.status == "blocked" and result.tier == "adapter"
    assert result.block and result.block.kind == "rate_limited"


@pytest.mark.parametrize(
    "failure",
    [asyncio.CancelledError(), HostCooldown("github.com", 60)],
    ids=["cancel", "cooldown"],
)
async def test_page_read_after_endpoint_failure_propagates_interruptions(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    gate = SchemeGate()
    transport = _api(lambda _: httpx.Response(503))
    async with Engine(
        cache=NullCache(), gate=gate, direct=DirectClient(gate, transport=transport)
    ) as engine:
        install_browser_read(monkeypatch, engine, AsyncMock(side_effect=failure))
        with pytest.raises(type(failure)) as raised:
            await engine.public.read(ISSUE, ScrapeOptions(), time.monotonic() + 10, True)
    assert raised.value is failure


@pytest.mark.parametrize("status", [404, 410])
async def test_endpoint_not_found_is_final_without_a_browser_read(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _api(lambda _: httpx.Response(status, json={"message": "Not Found"}))
    browser = FakeBrowser()
    result = await _scrape(monkeypatch, transport, browser)
    assert browser.calls == []
    assert result.tier == "adapter" and result.http_status == status
    assert result.status == "not_found"
    assert result.block and result.block.kind == f"http_{status}"


async def test_adapter_success_is_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    readme = ("A sufficiently long fixture readme with useful prose. " * 8).encode()
    payload = {"name": "README.md", "encoding": "base64", "content": base64.b64encode(readme)}

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.github.com/repos/owner/project/readme"
        return httpx.Response(200, json={**payload, "content": payload["content"].decode()})

    browser = FakeBrowser()
    result = await _scrape(
        monkeypatch, _api(respond), browser, url="https://github.com/owner/project#readme"
    )
    assert browser.calls == []
    assert result.status == "ok" and result.tier == "adapter"
    assert "fixture readme" in result.markdown
    assert "site_api_unavailable" not in result.diagnostics.warnings
