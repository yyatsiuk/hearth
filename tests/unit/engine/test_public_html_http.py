from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import ConnectedBrowserSettings, PolicySettings, RecoverySettings, Settings
from hearth.egress.transport import RoutedTransport
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.direct.client import RawResource
from hearth.engine.ladder.public import _Adapted
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission
from tests.support.engine_defaults import SchemeGate
from tests.support.fake_engine import page

ORIGIN = "https://example-forum.com"
URL = ORIGIN + "/reports/bridge"
ARTICLE = (
    "<html><head><title>Bridge inspection report</title></head><body><article>"
    "<h1>Bridge inspection report</h1>"
    + "".join(
        f"<p>Report {i}. Inspectors surveyed the northern span and tested the steel joints "
        "while engineers measured the load and verified the supports against the plans.</p>"
        for i in range(5)
    )
    + "</article></body></html>"
)


def routes(
    monkeypatch: pytest.MonkeyPatch,
    respond: Callable[[httpx.Request], httpx.Response],
    handoffs: list[RawResource | None] | None = None,
) -> tuple[list[httpx.Request], list[str]]:
    requests: list[httpx.Request] = []
    renders: list[str] = []

    async def receive(transport: RoutedTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    async def browser(
        reader: BrowserReader,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool = False,
        prefetched: RawResource | None = None,
    ) -> ScrapeResult:
        renders.append(url)
        if handoffs is not None:
            handoffs.append(prefetched)
        return ScrapeResult(page(url, text="Rendered fixture"))

    monkeypatch.setattr(RoutedTransport, "handle_async_request", receive)
    monkeypatch.setattr(BrowserReader, "read", browser)
    return requests, renders


async def test_normal_scrape_reads_public_article_without_chrome_or_session_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/bridge"):
            return httpx.Response(
                302, headers={"location": "/report", "set-cookie": "visit=123; Path=/"}
            )
        return httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html"})

    requests, renders = routes(monkeypatch, serve)
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape_with_artifact(URL, ScrapeOptions(browser_http=True))
        assert read.raw and read.document.ok and read.document.tier == "direct"
        assert "Inspectors surveyed" in read.document.markdown and read.document.url == URL
        assert read.document.final_url == ORIGIN + "/report"
        assert (await engine.scrape(URL, ScrapeOptions(browser_http=True))).cached
        assert not renders
        assert (
            await engine.scrape(URL, ScrapeOptions(browser_http=False))
        ).markdown == "Rendered fixture"
    assert len(requests) == 2 and renders == [URL]
    for request in requests:
        assert request.headers["user-agent"].startswith("hearth/")
        assert request.headers["accept"] == "text/html, application/xhtml+xml"
        assert "cookie" not in request.headers


@pytest.mark.parametrize(
    ("configured", "html_on", "file_on"),
    [({"enabled": True}, False, True), ({"public_html": True}, True, False)],
)
async def test_independent_config_defaults_use_the_matching_explicit_cache_partition(
    monkeypatch: pytest.MonkeyPatch, configured: dict[str, bool], html_on: bool, file_on: bool
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".txt"):
            # Each live read gets a distinct revision, so a hit identifies its source row.
            return httpx.Response(200, text=f"Public text file, revision {len(requests)}")
        return httpx.Response(200, html=ARTICLE)

    requests, _ = routes(monkeypatch, serve)
    async with Engine(Settings(browser_http=configured), gate=SchemeGate(), passes=None) as engine:
        for url, expected in ((URL, html_on), (URL + ".txt", file_on)):
            initial = await engine.scrape(url)
            assert initial.ok and not initial.cached
            if url == URL:
                assert (initial.meta.get("html_source") == "http") == html_on
            same = await engine.scrape(url, ScrapeOptions(browser_http=expected))
            different = await engine.scrape(url, ScrapeOptions(browser_http=not expected))
            assert same.cached and not different.cached
            assert different.ok and different.markdown != initial.markdown
            repeated = await engine.scrape(url)
            assert repeated.cached and repeated.markdown == initial.markdown
            if url == URL:
                assert (different.meta.get("html_source") == "http") != html_on
        assert engine._browser_http.enabled(ScrapeOptions()) == file_on


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        # A 401 page with no sign-in form or authentication scheme is the edge's refusal.
        (401, {}, "blocked"),
        (401, {"www-authenticate": 'Basic realm="members"'}, "login_wall"),
        (403, {}, "blocked"),
        (429, {}, "blocked"),
        # A 403 or 503 that asks to wait is a rate limit (policy/throttle.py asks_to_wait).
        (403, {"retry-after": "0"}, "blocked"),
        (403, {"ratelimit-remaining": "0"}, "blocked"),
        (503, {"retry-after": "0"}, "blocked"),
        (503, {"retry-after": "30"}, "blocked"),
        (200, {"cf-mitigated": "challenge"}, "blocked"),
        (404, {}, "not_found"),
    ],
)
async def test_explicit_refusal_never_triggers_another_origin_read(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], expected: str
) -> None:
    requests, renders = routes(
        monkeypatch,
        lambda _: httpx.Response(
            status, text=ARTICLE, headers={"content-type": "text/html", **headers}
        ),
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(URL, ScrapeOptions(browser_http=True, browser_recovery=True))
    assert read.status == expected and read.http_status == status and not read.markdown
    assert len(requests) == 1 and not renders


@pytest.mark.parametrize(
    "headers",
    [
        {"ratelimit-remaining": "0"},
        {"x-ratelimit-remaining": "0"},
        {"retry-after": "0"},
        {"retry-after": "120"},
    ],
)
async def test_a_success_is_the_page_whatever_its_rate_headers(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    requests, renders = routes(
        monkeypatch,
        lambda _: httpx.Response(
            200, text=ARTICLE, headers={"content-type": "text/html", **headers}
        ),
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert read.ok and read.tier == "direct" and read.http_status == 200
    assert "Inspectors surveyed" in read.markdown
    assert len(requests) == 1 and not renders


@pytest.mark.parametrize("wait", ["0", "5"])
async def test_a_redirect_with_retry_after_is_followed_to_the_page(
    monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/bridge"):
            return httpx.Response(302, headers={"location": "/report", "retry-after": wait})
        return httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html"})

    requests, renders = routes(monkeypatch, serve)
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert read.ok and read.final_url == ORIGIN + "/report"
    assert "Inspectors surveyed" in read.markdown
    assert len(requests) == 2 and not renders


async def test_a_503_that_names_a_wait_is_not_called_a_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routes(
        monkeypatch,
        lambda _: httpx.Response(503, text="Down for maintenance", headers={"retry-after": "60"}),
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert read.status == "blocked" and read.block and read.block.kind == "rate_limited"
    assert "rate limit" not in read.block.evidence.lower()
    assert read.meta["retry_after"] == "60"


async def test_javascript_shell_falls_through_to_normal_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, renders = routes(
        monkeypatch,
        lambda _: httpx.Response(200, html="<div id='app'></div><script src='/app.js'></script>"),
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert read.markdown == "Rendered fixture"
    assert len(requests) == 1 and renders == [URL]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"vary": "Accept-Encoding"},
        {"set-cookie": "x=1"},
        {"set-cookie2": "x=1"},
        {"vary": "*"},
        {"vary": "Cookie"},
        {"vary": "Authorization"},
        {"vary": "User-Agent"},
        {"cache-control": "private"},
        {"cache-control": "no-store"},
        {"content-range": "bytes 0-20/100"},
        {"content-disposition": "attachment"},
        {"content-type": "text/plain"},
    ],
)
async def test_only_complete_public_html_can_supply_the_browser_navigation(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    handoffs: list[RawResource | None] = []
    shell = "<html><div id='app'></div><script src='/app.js'></script></html>"
    requests, _ = routes(
        monkeypatch,
        lambda _: httpx.Response(
            200,
            text=shell,
            headers={
                "content-type": "text/html",
                "content-security-policy": "script-src 'self'",
                **headers,
            },
        ),
        handoffs,
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.ok and len(requests) == 1
    if headers.get("content-type") == "text/plain":
        assert doc.content_type == "text" and doc.markdown == shell
        assert not handoffs
        return
    assert len(handoffs) == 1
    if not headers or headers == {"vary": "Accept-Encoding"}:
        assert handoffs[0] and handoffs[0].body == shell.encode()
        assert handoffs[0].headers["content-security-policy"] == "script-src 'self'"
    else:
        assert handoffs == [None]


async def test_redirected_html_is_not_used_as_original_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handoffs: list[RawResource | None] = []

    def serve(request: httpx.Request) -> httpx.Response:
        return (
            httpx.Response(302, headers={"location": "/page"})
            if request.url.path.endswith("bridge")
            else httpx.Response(200, html="<html><script src='/app.js'></script></html>")
        )

    routes(monkeypatch, serve, handoffs)
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        assert (await engine.scrape(URL, ScrapeOptions(browser_http=True))).ok
    assert handoffs == [None]


@pytest.mark.parametrize(
    ("title", "prompt"),
    [
        ("Verifying your browser | Example", "Complete the check below to continue to Example."),
        ("Security Check - Example Guard", "Please complete the security check to continue."),
    ],
)
async def test_short_verification_prompt_stops_even_when_it_needs_scripts(
    monkeypatch: pytest.MonkeyPatch, title: str, prompt: str
) -> None:
    html = (
        f"<html><head><title>{title}</title></head><body><p>{prompt}</p>"
        "<script src='/widget.js'></script></body></html>"
    )
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(200, html=html))
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True, browser_recovery=True))
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert not doc.markdown and not renders and len(requests) == 1


async def test_security_guide_with_a_significant_article_is_still_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = ARTICLE.replace(
        "<title>Bridge inspection report", "<title>Verifying your browser"
    ).replace("Report 0.", "A security prompt may say complete the check below to continue.")
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(200, html=html))
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.ok and "Inspectors surveyed" in doc.markdown and len(requests) == 1 and not renders


@pytest.mark.parametrize(
    "options",
    [
        ScrapeOptions(browser_http=True, wait_for="#ready"),
        ScrapeOptions(browser_http=True, mode="full"),
        ScrapeOptions(browser_http=True, screenshots=True),
        ScrapeOptions(browser_http=True, include_images=True),
    ],
)
async def test_render_options_skip_http_probe(
    monkeypatch: pytest.MonkeyPatch, options: ScrapeOptions
) -> None:
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(200, html=ARTICLE))
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        assert (await engine.scrape(URL, options)).markdown == "Rendered fixture"
    assert not requests and renders == [URL]


async def test_connected_application_origin_keeps_rendered_login_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(401))
    config = Settings(connected_browser=ConnectedBrowserSettings(login_fallback_origins=(ORIGIN,)))
    async with Engine(config, gate=SchemeGate(), passes=None) as engine:
        assert (
            await engine.scrape(URL, ScrapeOptions(browser_http=True))
        ).markdown == "Rendered fixture"
    assert not requests and renders == [URL]


@pytest.mark.parametrize(
    ("kind", "expected_chunks"),
    [
        ("declared-big", 0),
        ("streamed-big", 9),
        # An encoding hearth has no bounded decoder for is refused before the body is read;
        # a body labelled gzip that is not stops at its first chunk (engine/direct/inflate.py).
        ("encoded", 0),
        ("corrupt-gzip", 1),
        ("mislabeled-html", 1),
    ],
)
async def test_unusable_html_body_returns_to_chrome_with_bounded_transfer(
    monkeypatch: pytest.MonkeyPatch, kind: str, expected_chunks: int
) -> None:
    chunks = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for index in range(20):
                chunks.append(index)
                yield b"<!doctype html>".ljust(64 * 1024) if index == 0 else b" " * (64 * 1024)

    headers = {"content-type": "text/html"}
    if kind == "declared-big":
        headers["content-length"] = str(20 * 64 * 1024)
    elif kind == "encoded":
        headers["content-encoding"] = "br"
    elif kind == "corrupt-gzip":
        headers["content-encoding"] = "gzip"
    elif kind == "mislabeled-html":
        headers["content-type"] = "application/octet-stream"
    requests, renders = routes(
        monkeypatch, lambda _: httpx.Response(200, headers=headers, stream=Body())
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.markdown == "Rendered fixture" and len(requests) == 1 and renders == [URL]
    assert len(chunks) == expected_chunks
    assert "html_source" not in doc.meta and "public_http" not in doc.meta


@pytest.mark.parametrize("status", [200, 400])
async def test_body_interruption_defers_only_a_successful_response(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"<html>Partial article"
            raise httpx.RemoteProtocolError("Peer closed the connection")

    requests, renders = routes(
        monkeypatch,
        lambda _: httpx.Response(
            status, headers={"content-type": "text/html"}, stream=Interrupted()
        ),
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert len(requests) == 1 and doc.ok == (status == 200)
    assert renders == ([URL] if status == 200 else [])
    assert "html_source" not in doc.meta and "public_http" not in doc.meta


class PublicCopyGate(SchemeGate):
    async def allows_fallback(self, url: str) -> Admission:
        return Admission(allowed=url != ORIGIN + "/private")


@pytest.mark.parametrize("cached_refusal", [False, True])
async def test_public_http_refusal_can_read_an_independent_archive(
    monkeypatch: pytest.MonkeyPatch, cached_refusal: bool
) -> None:
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    capture = f"https://web.archive.org/web/{timestamp}/{URL}"
    read_url = f"https://web.archive.org/web/{timestamp}if_/{URL}"
    lookups = 0

    def serve(request: httpx.Request) -> httpx.Response:
        nonlocal lookups
        if str(request.url) == URL:
            return httpx.Response(403, text="Access denied")
        assert request.url.params["url"] == URL
        if request.url.host == "web.archive.org":
            return httpx.Response(200, json=[])  # the index holds none either
        assert request.url.host == "archive.org"
        lookups += 1
        if cached_refusal and lookups == 1:
            return httpx.Response(200, json={"archived_snapshots": {}})
        closest = {"available": True, "status": "200", "timestamp": timestamp, "url": capture}
        return httpx.Response(200, json={"archived_snapshots": {"closest": closest}})

    requests, renders = routes(monkeypatch, serve)
    settings = Settings(recovery=RecoverySettings(archive=True))
    async with Engine(settings, gate=PublicCopyGate(), passes=None) as engine:
        options = ScrapeOptions(browser_http=True, browser_recovery=True)
        if cached_refusal:
            assert (await engine.scrape(URL, options)).status == "blocked"
        result = await engine.scrape_with_artifact(URL, options)
    assert result.document.ok and "archived_copy" in result.document.diagnostics.warnings
    assert result.document.url == URL and result.document.meta["read_instead"] == capture
    assert result.document.meta["original_state"] == "is blocked (http_403)"
    assert result.raw is None
    first = ["archive.org", "web.archive.org"] if cached_refusal else []
    assert [r.url.host for r in requests] == ["example-forum.com", *first, "archive.org"]
    assert renders == [read_url]


async def test_archive_lookup_redirect_cannot_send_another_request_to_refusing_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Peer:
        def get_extra_info(self, key: str) -> tuple[str, int]:
            return ("93.184.216.34", 443)

    async def resolve(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    def serve(request: httpx.Request) -> httpx.Response:
        peer = {"network_stream": Peer()}
        if request.url.host in {"archive.org", "web.archive.org"}:
            return httpx.Response(302, headers={"location": ORIGIN + "/other"}, extensions=peer)
        return httpx.Response(403, extensions=peer)

    requests, renders = routes(monkeypatch, serve)
    settings = Settings(
        recovery=RecoverySettings(archive=True),
        policy_defaults=PolicySettings(default_jitter_s=0, default_min_interval_s=0),
    )
    gate = PolicyGate(settings, resolver=resolve)
    async with Engine(settings, gate=gate, passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.status == "blocked" and doc.http_status == 403
    asked = [r.url.host for r in requests]
    assert asked == ["example-forum.com", "archive.org", "web.archive.org"] and not renders
    assert (await gate.allows(URL)).allowed


async def test_disallowed_redirect_target_suppresses_public_copies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if str(request.url) == URL:
            return httpx.Response(302, headers={"location": ORIGIN + "/private"})
        return httpx.Response(403)

    requests, renders = routes(monkeypatch, serve)
    settings = Settings(recovery=RecoverySettings(archive=True))
    async with Engine(settings, gate=PublicCopyGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.status == "blocked" and doc.final_url == ORIGIN + "/private"
    assert [str(r.url) for r in requests] == [URL, ORIGIN + "/private"] and not renders


async def test_public_denial_skips_paid_handoff_when_copy_disclosure_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(403, html=ARTICLE))
    async with Engine(gate=SchemeGate(), passes=None) as engine:

        async def forbidden(*args: object, **kwargs: object) -> None:
            raise AssertionError(
                "A refused public origin must not trigger another provider request"
            )

        monkeypatch.setattr(engine._fallback, "recover", forbidden)
        options = ScrapeOptions(browser_http=True, fallback=True)
        first, cached = await engine.scrape(URL, options), await engine.scrape(URL, options)
    assert first.status == cached.status == "blocked" and cached.cached
    assert len(requests) == 1 and not renders


async def test_adapter_failure_never_masks_explicit_http_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(403, html=ARTICLE))
    async with Engine(gate=SchemeGate(), passes=None) as engine:

        async def adapter(*args: object) -> _Adapted:
            return _Adapted(
                ScrapeResult(page(URL).model_copy(update={"status": "error", "tier": "adapter"})),
                endpoint_failed=True,
            )

        monkeypatch.setattr(engine.public, "adapt", adapter)
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert doc.status == "blocked" and doc.http_status == 403 and len(requests) == 1 and not renders


@pytest.mark.parametrize(
    ("status", "headers", "message", "render"),
    [
        (400, {}, "Bad request", True),
        (405, {}, "Method not supported", True),
        (406, {"vary": "Accept"}, "Not Acceptable", True),
        (406, {"vary": "Accept"}, "Access denied", False),
        (406, {}, "Not Acceptable", False),
        (451, {}, "Restricted", False),
    ],
)
async def test_request_format_mismatch_can_render_but_access_refusal_stands(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    headers: dict[str, str],
    message: str,
    render: bool,
) -> None:
    requests, renders = routes(
        monkeypatch, lambda _: httpx.Response(status, text=message, headers=headers)
    )
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert len(requests) == 1 and bool(renders) == render
    assert doc.ok == render
    if not render:
        assert doc.http_status == status and not doc.markdown


async def test_private_redirect_peer_is_never_contacted(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",) if host == "example-forum.com" else ("127.0.0.1",)

    class PublicPeer:
        def get_extra_info(self, key: str) -> tuple[str, int]:
            return ("93.184.216.34", 443)

    requests, renders = routes(
        monkeypatch,
        lambda _: httpx.Response(
            302,
            headers={"location": "https://internal.example-forum.com/private"},
            extensions={"network_stream": PublicPeer()},
        ),
    )
    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(default_jitter_s=0, default_min_interval_s=0)),
        resolver=resolve,
    )
    async with Engine(gate=gate, passes=None) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(browser_http=True))
    assert not doc.ok and doc.block and doc.block.kind == "private_address"
    assert [str(request.url) for request in requests] == [URL] and not renders


@pytest.mark.parametrize("status", [202, 204])
async def test_a_data_url_that_answers_with_no_content_is_an_empty_success(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    requests, renders = routes(monkeypatch, lambda _: httpx.Response(status))
    async with Engine(gate=SchemeGate(), passes=None) as engine:
        read = await engine.scrape(ORIGIN + "/jobs/7.json")
    assert read.ok and read.http_status == status and not read.markdown and not read.block
    assert read.diagnostics.warnings == (f"http_{status}_no_content",)
    assert len(requests) == 1 and not renders
