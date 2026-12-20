"""One rule for what a status and its headers mean: rate limits, pauses, failure kinds.

A response asks the client to wait on a 429, on an error that carries Retry-After or an empty
quota (a 403 or 503), and before a redirect is followed. A 2xx is the page whatever its headers
(RFC 9110 10.2.3, RFC 6585). The rule is `policy/throttle.asks_to_wait`; every reader uses it.
"""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.egress.errors import network_kind
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.browser.fetch import _refused_response
from hearth.engine.challenge import controller
from hearth.engine.challenge.guard import NetworkGuard
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import DirectClient
from hearth.engine.direct.resources import from_raw
from hearth.engine.impersonate.body import HeaderBody, HeadersComplete
from hearth.fallback.credits import CreditLedger
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.document import render_document
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.policy.throttle import MAX_WAIT_S, AdaptiveThrottle, asks_to_wait, retry_after_seconds
from hearth.raw_resource import RawResource
from hearth.reading.request_budget import RequestBudget
from tests.support.fake_firecrawl import Clock, LocalPeer

HOST = "example.com"
PAGE = "https://example.com/page"
ADDRESS = "https://example.com/a"


@pytest.mark.parametrize(
    ("status", "headers", "asks"),
    [
        (429, {}, True),
        (429, {"retry-after": "0"}, True),
        (503, {"retry-after": "30"}, True),
        (503, {"retry-after": "Wed, 21 Oct 2099 07:28:00 GMT"}, True),
        (403, {"retry-after": "0"}, True),
        # A 403 or 503 whose quota headers say nothing remains asks to wait too.
        (403, {"x-ratelimit-remaining": "0"}, True),
        (503, {"ratelimit-remaining": "0"}, True),
        (403, {"X-RateLimit-Remaining": " 0 "}, True),
        # No signal: a plain refusal or outage is not a rate limit.
        (403, {}, False),
        (503, {}, False),
        (403, {"x-ratelimit-remaining": "12"}, False),
        (403, {"x-ratelimit-remaining": "3", "x-ratelimit-limit": "0"}, False),
        # An empty quota says nothing about other error statuses.
        (404, {"x-ratelimit-remaining": "0"}, False),
        # A 2xx is the page whatever its headers: an empty quota is a warning, not a refusal.
        (200, {"retry-after": "120"}, False),
        (200, {"retry-after": "0"}, False),
        (200, {"x-ratelimit-remaining": "0"}, False),
        (200, {"ratelimit-remaining": "0"}, False),
        (204, {"retry-after": "5"}, False),
        # A redirect asks for a wait only when it names a positive one.
        (302, {"location": "/b", "retry-after": "5"}, True),
        (301, {"location": "/b", "retry-after": "0"}, False),
    ],
)
def test_a_response_asks_to_wait_by_status_retry_after_and_quota_headers(
    status: int, headers: dict[str, str], asks: bool
) -> None:
    assert asks_to_wait(status, headers.get("retry-after"), headers) is asks


def throttle() -> AdaptiveThrottle:
    return AdaptiveThrottle(max_concurrency=2, min_interval_s=0.5)


def test_a_two_hundred_with_retry_after_pauses_nothing() -> None:
    limits = throttle()
    assert not limits.cooldown(HOST, ADDRESS, "3600", http_status=200, now=0)
    assert limits.pause(HOST, ADDRESS, now=0) == (0, None)


def test_a_redirect_that_asks_for_a_wait_pauses_the_address_it_names() -> None:
    limits = throttle()
    assert limits.cooldown(HOST, ADDRESS, "30", http_status=302, now=0)
    assert limits.pause(HOST, ADDRESS, now=0) == (30, ADDRESS)


def test_a_redirect_that_asks_for_no_wait_pauses_nothing() -> None:
    limits = throttle()
    assert not limits.cooldown(HOST, ADDRESS, "0", http_status=302, now=0)
    assert limits.pause(HOST, ADDRESS, now=0) == (0, None)


def test_a_host_pause_is_capped_at_an_hour() -> None:
    limits = throttle()
    assert limits.cooldown(HOST, ADDRESS, "999999999", http_status=429, now=0)
    assert limits.pause(HOST, ADDRESS, now=0) == (MAX_WAIT_S, None)


def test_an_address_pause_is_capped_at_an_hour() -> None:
    limits = throttle()
    assert limits.cooldown(HOST, ADDRESS, "999999999", http_status=503, now=0)
    assert limits.pause(HOST, ADDRESS, now=0) == (MAX_WAIT_S, ADDRESS)


@pytest.mark.parametrize("value", ["1e9", "99999999999", "Wed, 21 Oct 2099 07:28:00 GMT"])
def test_retry_after_seconds_never_exceeds_an_hour(value: str) -> None:
    assert retry_after_seconds(value, now=datetime(2026, 12, 19, tzinfo=UTC)) == MAX_WAIT_S


def test_retry_after_seconds_keeps_a_wait_inside_the_cap() -> None:
    now = datetime(2026, 12, 19, tzinfo=UTC)
    assert retry_after_seconds("90") == 90
    assert retry_after_seconds(format_datetime(now + timedelta(seconds=20)), now=now) == 20


def limited(status: int, headers: dict[str, str]) -> RawResource:
    url = "https://api.example.com/v1/items"
    return RawResource(url, url, status, headers, b"", datetime.now(UTC))


@pytest.mark.parametrize("header", ["0", "Mon, 01 Jan 2001 00:00:00 GMT"])
def test_a_429_that_says_retry_now_cools_the_endpoint_for_a_moment_not_ten_minutes(
    header: str,
) -> None:
    now = [100.0]
    cooldown = EndpointCooldown(clock=lambda: now[0], wall=lambda: 1_800_000_000.0)
    resource = limited(429, {"retry-after": header})
    cooldown.answered(resource)
    assert cooldown.remembered("api.example.com") is resource
    now[0] += 1.0
    assert cooldown.remembered("api.example.com") is None


def test_a_429_without_a_hint_still_cools_the_endpoint_for_ten_minutes() -> None:
    now = [100.0]
    cooldown = EndpointCooldown(clock=lambda: now[0])
    cooldown.answered(limited(429, {}))
    now[0] += 599.0
    assert cooldown.remembered("api.example.com") is not None
    now[0] += 2.0
    assert cooldown.remembered("api.example.com") is None


async def test_a_stored_firecrawl_retry_after_is_capped(tmp_path: Path) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "credits.db", clock=clock, sleep=clock.sleep)
    await ledger.defer("999999999")
    assert ledger._cooldown_delay() == MAX_WAIT_S


def verdict_text(status: int, headers: dict[str, str]) -> str:
    verdict = detect(status, headers, "https://example.com/a", "", "", "")
    assert verdict.status == "blocked" and verdict.block is not None
    assert verdict.block.kind == "rate_limited"
    return f"{verdict.block.evidence} {verdict.block.suggestion}".lower()


def test_a_maintenance_503_is_not_worded_as_a_rate_limit() -> None:
    text = verdict_text(503, {"retry-after": "3600"})
    assert "rate limit" not in text and "unavailable" in text
    assert "do not retry before" in text


def test_a_zero_reset_never_says_do_not_retry_before() -> None:
    for headers in ({"retry-after": "0"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "0"}):
        assert "do not retry before" not in verdict_text(403, headers)


def test_a_named_reset_still_says_when_to_retry() -> None:
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1893456000"}
    assert "do not retry before" in verdict_text(403, headers)
    assert "do not retry before" in verdict_text(429, {"retry-after": "30"})


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        # The address is never evidence of the failure.
        ("Page.goto: net::ERR_ABORTED at https://www.tlsexample.com/", "network"),
        ("Page.goto: net::ERR_EMPTY_RESPONSE at https://secure.sslshopper.com/x", "network"),
        ("Page.goto: net::ERR_ABORTED at https://example.com/timeout-page", "network"),
        ("Page.goto: net::ERR_ABORTED at https://example.com/connection-refused", "network"),
        (
            'Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating to "https://example.com'
            '/ssl-guide", waiting until "load"',
            "timeout",
        ),
        (
            'Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating to "https://example.com'
            '/refused", waiting until "load"',
            "timeout",
        ),
        # Chrome's own codes.
        ("Page.goto: net::ERR_TIMED_OUT at https://example.com/", "timeout"),
        ("Page.goto: net::ERR_CONNECTION_TIMED_OUT at https://example.com/", "timeout"),
        ("Page.goto: net::ERR_CONNECTION_RESET at https://example.com/", "refused"),
        ("Page.goto: net::ERR_CONNECTION_REFUSED at https://example.com/", "refused"),
        ("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/", "dns"),
        ("Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://example.com/", "tls"),
        ("Page.goto: net::ERR_SSL_PROTOCOL_ERROR at https://example.com/", "tls"),
        ("Page.goto: net::ERR_BLOCKED_BY_CLIENT at https://example.com/", "browser_refused"),
        # Other transports word their own failures.
        ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "tls"),
        ("[Errno 54] Connection reset by peer", "refused"),
        ("The read timed out", "timeout"),
        ("All connection attempts failed", "network"),
    ],
)
def test_a_failure_kind_comes_from_the_error_not_from_the_address(message: str, kind: str) -> None:
    assert network_kind(message) == kind


def _gate(now: list[float]) -> PolicyGate:
    async def sleep(delay: float) -> None:
        now[0] += delay

    return PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: now[0],
        sleep=sleep,
        random=lambda: 0,
    )


def _redirecting(starts: list[float], now: list[float], wait: str) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        starts.append(now[0])
        if request.url.path == "/file.txt":
            return httpx.Response(
                302,
                headers={"location": "/moved.txt", "retry-after": wait},
                extensions={"network_stream": LocalPeer()},
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            content=b"Readable file text",
            extensions={"network_stream": LocalPeer()},
        )

    return httpx.MockTransport(respond)


async def test_a_redirect_with_retry_after_is_followed_after_its_wait() -> None:
    now, starts = [0.0], []
    gate = _gate(now)
    async with DirectClient(gate, transport=_redirecting(starts, now, "5")) as client:
        raw = await client.fetch("http://127.0.0.1/file.txt", timeout=5)
    assert raw.status == 200 and raw.body == b"Readable file text"
    assert raw.final_url == "http://127.0.0.1/moved.txt" and raw.redirect_count == 1
    assert starts == [0, 5]
    document = from_raw(raw)
    assert document is not None and document.ok and document.markdown == "Readable file text"


async def test_a_redirect_that_asks_for_no_wait_is_followed_without_a_pause() -> None:
    now, starts = [0.0], []
    async with DirectClient(_gate(now), transport=_redirecting(starts, now, "0")) as client:
        raw = await client.fetch("http://127.0.0.1/file.txt", timeout=5)
    # Only the host's ordinary one-second spacing separates the two requests.
    assert raw.status == 200 and starts == [0, 1]


async def test_a_redirect_wait_longer_than_the_read_is_reported_as_a_pause() -> None:
    now, starts = [0.0], []
    async with DirectClient(_gate(now), transport=_redirecting(starts, now, "3600")) as client:
        with pytest.raises(HostCooldown) as pause:
            async with RequestBudget(2, exclude_queue=False):
                await client.fetch("http://127.0.0.1/file.txt", timeout=5)
    # Only the redirecting request was sent; the pause names the address it was sent to.
    assert starts == [0] and pause.value.block.kind == "rate_limited"
    assert pause.value.address == "http://127.0.0.1/moved.txt"


def _empty(status: int, headers: dict[str, str] | None = None) -> RawResource:
    url = "https://api.example.com/v1/jobs/7"
    return RawResource(url, url, status, headers or {}, b"", datetime.now(UTC))


@pytest.mark.parametrize(("status", "words"), [(204, "no content"), (202, "accepted")])
def test_an_empty_204_or_202_is_a_successful_empty_response_not_an_error(
    status: int, words: str
) -> None:
    document = from_raw(_empty(status, {"retry-after": "5"} if status == 202 else {}))
    assert document is not None and document.ok and document.http_status == status
    assert document.block is None and document.markdown == "" and document.stats.words == 0
    assert document.diagnostics.warnings == (f"http_{status}_no_content",)
    reply = render_document(document)
    assert f"HTTP {status}" in reply and words in reply.lower()
    assert "empty_body" not in reply


def test_an_empty_200_is_still_an_error() -> None:
    document = from_raw(_empty(200, {"content-type": "application/json"}))
    assert document is not None and document.status == "error"
    assert document.block is not None and document.block.kind == "empty_body"


def _main_response(status: int, headers: dict[str, str]) -> dict[str, object]:
    return {
        "requestId": "main",
        "request": {"url": "https://example.com/start"},
        "resourceType": "Document",
        "frameId": "main",
        "responseStatusCode": status,
        "responseHeaders": [{"name": name, "value": value} for name, value in headers.items()],
    }


async def _guard() -> NetworkGuard:
    async def send(*args: object) -> dict[str, object]:
        return {}

    browser = SimpleNamespace(cdp=SimpleNamespace(send=send), session_id="session", target_id="tab")
    guard = NetworkGuard(browser, PolicyGate(Settings()), {})  # type: ignore[arg-type]
    guard.main_frame = "main"
    return guard


async def test_a_wait_on_a_redirect_step_is_not_kept_for_the_page_it_leads_to() -> None:
    guard = await _guard()
    await guard.response_headers(_main_response(302, {"Retry-After": "5", "Location": "/page"}))
    await guard.response_headers(_main_response(200, {"Content-Type": "text/html"}))
    assert guard.retry_after == "" and guard.response is not None and guard.response[0] == 200


async def test_a_final_503_with_a_wait_is_kept_as_the_pages_rate_limit() -> None:
    guard = await _guard()
    await guard.response_headers(_main_response(302, {"Retry-After": "5", "Location": "/page"}))
    await guard.response_headers(_main_response(503, {"Retry-After": "30"}))
    assert guard.retry_after == "30"


async def test_a_two_hundred_with_retry_after_leaves_no_wait() -> None:
    guard = await _guard()
    await guard.response_headers(_main_response(200, {"Retry-After": "0"}))
    assert guard.retry_after == ""


def _recovery_candidate(status: int, retry: str, text: str) -> controller.RecoveryRead:
    return controller.RecoveryRead(
        Document(
            url=PAGE,
            final_url=PAGE,
            status="ok",
            http_status=status,
            tier="browser_recovery",
            markdown=text,
            meta={"retry_after": retry},
            fetched_at=datetime.now(UTC),
        )
    )


@pytest.mark.parametrize(
    ("status", "retry", "kept"),
    [(200, "5", True), (200, "0", True), (200, "", True), (503, "30", False), (429, "", False)],
)
async def test_a_recovered_page_is_rate_limited_only_by_its_own_final_status(
    monkeypatch: pytest.MonkeyPatch, status: int, retry: str, kept: bool
) -> None:
    settings = Settings()
    recovery = controller.BrowserRecovery(settings, PolicyGate(settings), asyncio.Semaphore(1))
    wall = Document(
        url=PAGE,
        final_url=PAGE,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Open it"),
    )
    text = "This fixture has enough readable text to stand for an article. " * 6

    async def read(*args: object, **kwargs: object) -> controller.RecoveryRead:
        return _recovery_candidate(status, retry, text)

    monkeypatch.setattr(controller, "read_with_artifact", read)
    result = await recovery.recover(
        wall, ScrapeOptions(browser_recovery=True), time.monotonic() + 75
    )
    assert result is not None
    if kept:
        assert result.document.ok and result.document.markdown == text
    else:
        assert result.document.block is not None and result.document.block.kind == "rate_limited"
        assert result.document.markdown == ""


@pytest.mark.parametrize(
    ("status", "headers", "refused"),
    [
        (200, {"retry-after": "120"}, False),
        (200, {"retry-after": "0"}, False),
        # Chrome follows a redirect itself and cannot wait first, so a positive wait stops it.
        (302, {"location": "/next", "retry-after": "5"}, True),
        (302, {"location": "/next", "retry-after": "0"}, False),
        (200, {}, False),
        (429, {}, True),
        (403, {}, True),
        (503, {"retry-after": "30"}, True),
        (503, {}, False),
        (200, {"cf-mitigated": "challenge"}, True),
    ],
)
def test_an_original_public_read_stops_only_at_a_refusal(
    status: int, headers: dict[str, str], refused: bool
) -> None:
    assert _refused_response(status, headers) is refused


def _headers(body: HeaderBody, status: int, **headers: str) -> None:
    body.header(f"HTTP/2 {status}\r\n".encode())
    for key, value in headers.items():
        body.header(f"{key.replace('_', '-')}: {value}\r\n".encode())
    body.header(b"\r\n")


def test_the_native_reader_takes_the_body_of_a_success_that_carries_retry_after() -> None:
    body = HeaderBody()
    _headers(body, 200, content_type="application/pdf", retry_after="30")
    body.content(b"%PDF-1.7 fixture")
    assert bytes(body.body) == b"%PDF-1.7 fixture"


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (429, {}),
        (503, {"retry_after": "30"}),
        (403, {"retry_after": "0"}),
        (302, {"location": "/b"}),
    ],
)
def test_the_native_reader_stops_at_the_headers_of_a_limit_or_a_redirect(
    status: int, headers: dict[str, str]
) -> None:
    body = HeaderBody()
    with pytest.raises(HeadersComplete):
        _headers(body, status, **headers)
    assert bytes(body.body) == b""
