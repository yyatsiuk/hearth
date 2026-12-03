from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine.detect.verdict import detect, stale_page_verdict
from hearth.engine.direct.client import DirectClient, RawResource, content_kind, looks_direct
from hearth.engine.direct.public_html_http import read_response
from hearth.engine.http_first.extract import read_plain
from hearth.models import DocStats, Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.ports import Admission
from tests.support.engine_defaults import SchemeGate


@pytest.mark.parametrize(
    ("status", "headers", "title", "text", "markers", "want", "kind"),
    [
        (403, {"cf-mitigated": "challenge"}, "", "", "", "blocked", "cloudflare_challenge"),
        (
            200,
            {},
            "Just a moment...",
            "Checking your browser",
            "cf-chl-widget",
            "blocked",
            "cloudflare_challenge",
        ),
        (403, {}, "Verify", "Verify you are human", "captcha-delivery.com", "blocked", "datadome"),
        (403, {}, "Blocked", "Press and hold", "px-captcha", "blocked", "perimeterx"),
        (
            403,
            {},
            "Access Denied",
            "Access denied Reference #42",
            "errors.edgesuite.net",
            "blocked",
            "akamai",
        ),
        (200, {}, "Security check", "Verify you are human", "captcha", "blocked", "waf_generic"),
        (403, {}, "", "", "", "blocked", "http_403"),
        (429, {}, "", "", "", "blocked", "http_429"),
        (401, {}, "", "", "", "login_wall", "login_required"),
        (999, {}, "", "", "", "login_wall", "login_required"),
        (404, {}, "", "", "", "not_found", "http_404"),
        (410, {}, "", "", "", "not_found", "http_410"),
        (
            200,
            {},
            "Consent required",
            "Before you continue, choose your consent preferences",
            "dialog",
            "consent_wall",
            "consent_required",
        ),
    ],
)
def test_classifies_evidence(
    status: int, headers: dict[str, str], title: str, text: str, markers: str, want: str, kind: str
) -> None:
    verdict = detect(status, headers, "https://example.com", title, text, markers)
    assert verdict.status == want
    assert verdict.block is not None and verdict.block.kind == kind


@pytest.mark.parametrize("retry", ["", "120", "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_plain_rate_limit_reports_a_wait_and_the_supplied_retry_time(retry: str) -> None:
    raw = RawResource(
        "https://example.org/login",
        "https://example.org/login",
        429,
        {"retry-after": retry} if retry else {},
        b"<main>Too many requests</main>",
        datetime.now(UTC),
    )
    direct = read_response(raw, ScrapeOptions())
    assert direct is not None
    browser = read_plain(raw, ScrapeOptions())
    for doc in (direct, browser):
        header = render_header(doc)
        assert "rate limit" in header.lower() or "rate_limited" in header
        assert "browser" not in header.split("Next step:")[-1] and "unlock" not in header
        assert "wait" in header.lower() or "do not retry before" in header.lower()
        if retry:
            assert retry.lower() in header.lower()


@pytest.mark.parametrize(
    ("status", "headers", "body", "kind"),
    [
        (404, {}, "This DOI cannot be found in the DOI System.", "http_404"),
        (404, {}, "Verify you are human before continuing.", "cloudflare_challenge"),
        (
            404,
            {},
            "This DOI cannot be found in the DOI System. Verify you are human before continuing.",
            "cloudflare_challenge",
        ),
        (
            404,
            {"cf-mitigated": "challenge"},
            "This DOI cannot be found in the DOI System.",
            "cloudflare_challenge",
        ),
        (200, {}, "This DOI cannot be found in the DOI System.", "cloudflare_challenge"),
    ],
)
def test_missing_doi_with_challenge_marker(
    status: int, headers: dict[str, str], body: str, kind: str
) -> None:
    verdict = detect(
        status,
        headers,
        "https://doi.org/10.0000/example",
        "Error: DOI Not Found",
        body,
        "cf-chl-id",
    )
    assert verdict.status == ("not_found" if kind == "http_404" else "blocked")
    assert verdict.block is not None and verdict.block.kind == kind


def test_article_about_challenges_is_not_a_challenge() -> None:
    verdict = detect(
        200,
        {},
        "https://example.com",
        "How Cloudflare works",
        "Cloudflare CAPTCHA protections " * 300,
        "article",
    )
    assert verdict.status == "ok"


def test_non_success_status_does_not_hide_a_complete_article() -> None:
    verdict = detect(
        521, {}, "https://example.com", "Real article", "Body content " * 400, "article"
    )
    assert verdict.status == "ok" and "http_521_with_content" in verdict.warnings


def test_reddit_humanity_page_is_blocked_without_a_captcha_marker() -> None:
    verdict = detect(
        200,
        {},
        "https://www.reddit.com/comments/abc",
        "Reddit",
        "Prove your humanity. Take a quick break and try again.",
        "main",
    )
    assert verdict.status == "blocked"


def test_direct_hints_do_not_override_magic_or_type() -> None:
    assert looks_direct("https://example.com/pdf/1234")
    assert looks_direct("https://raw.githubusercontent.com/org/repo/main/a.py")
    assert content_kind(b"%PDF-1.7\n", "application/octet-stream") == "pdf"
    assert content_kind(b"<html>challenge</html>", "text/html") == "html"
    assert content_kind(b"abc", "application/octet-stream") == "binary"


async def test_direct_checks_every_redirect_before_requesting_target() -> None:
    requested = []

    class Gate(SchemeGate):
        async def allows(self, url: str) -> Admission:
            return Admission(allowed="private" not in url, reason="private target")

    async def transport(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://private.invalid/secret"})

    async with DirectClient(Gate(), transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(PermissionError, match="private target"):
            await client.fetch("https://example.com/a.txt", timeout=5)
    assert requested == ["https://example.com/a.txt"]


async def test_direct_streaming_cap_and_http2_user_agent() -> None:
    async def transport(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"].startswith("hearth/")
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"x" * 200)

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ValueError, match="size cap"):
            await client.fetch("https://example.com/a.txt", timeout=5, max_bytes=100)


def test_raw_resource_round_trip(tmp_path) -> None:
    original = RawResource(
        url="https://example.com/test",
        final_url="https://example.com/a.txt",
        status=200,
        headers={"content-type": "text/plain"},
        body=b"hello",
        fetched_at=datetime.now(UTC),
    )
    original.save(tmp_path / "raw")
    assert RawResource.load(tmp_path / "raw") == original


def test_workspace_signin_redirect_is_a_login_wall() -> None:
    verdict = detect(
        200,
        {},
        "https://app.example.com/workspace-signin",
        "Find your workspace",
        "Sign in to your workspace",
        "",
    )
    assert verdict.status == "login_wall"


@pytest.mark.parametrize(
    ("path", "landing", "status"),
    [
        ("/products/lamp", "/", "not_found"),
        ("/products/lamp", "/index.html", "not_found"),
        ("/products/lamp", "/?utm_source=old", "not_found"),
        ("/home", "/", "ok"),
        ("/products/lamp", "/?item=123", "ok"),
        ("/products/lamp", "/products/new-lamp", "ok"),
    ],
)
def test_redirect_target_is_a_home_document(path: str, landing: str, status: str) -> None:
    origin = "https://example-forum.com"
    raw = RawResource(
        origin + path,
        origin + landing,
        200,
        {},
        b"<title>Store</title><main>Welcome to our store</main>",
        datetime.now(UTC),
    )
    doc = read_plain(raw, ScrapeOptions())
    assert doc.status == status
    if status == "not_found":
        assert not doc.markdown and doc.block and landing in doc.block.evidence


_UNAVAILABLE = (
    "<h1>Thank you for visiting</h1><p>We are updating this site. The content you asked for"
    " may be unavailable or may have moved. These links may help:</p><ul>"
    '<li><a href="/travel">Travel</a></li><li><a href="/contact">Contact us</a></li></ul>'
)


@pytest.mark.parametrize(
    ("path", "landing", "title", "body", "status"),
    [
        # A missing page sent to the site's 404 page, answered with 200 (Sitecore's pattern).
        (
            "/programs/census/truck-volumes",
            "/Configuration/Error-Pages/Error-404-Page?item=%2fprograms%2fcensus%2ftruck-volumes",
            "Content Not Available | Agency",
            _UNAVAILABLE,
            "not_found",
        ),
        ("/files/annual-report", "/pagenotfound.aspx", "Agency", _UNAVAILABLE, "not_found"),
        # Titled as missing content on another path, with none of the address's words.
        (
            "/projects/district-4/bay-county-bridge",
            "/notices",
            "Content Not Available | Agency",
            _UNAVAILABLE,
            "not_found",
        ),
        ("/reports/annual-traffic", "/error.aspx", "Agency", _UNAVAILABLE, "not_found"),
        # Not redirected: a page titled "Not available" is still a page.
        (
            "/status/parking",
            "/status/parking",
            "Content Not Available | City",
            "<p>Parking permits are not sold on weekends. Call the office.</p>",
            "ok",
        ),
        # Redirected and titled so, but about the page that was asked for.
        (
            "/permits/parking-renewal",
            "/permits/renewals",
            "Page Not Available | City",
            "<p>Parking renewal is closed online this week. Call the office.</p>",
            "ok",
        ),
        # The address itself names an error page.
        ("/docs/http/404", "/docs/status/404", "The 404 status | Docs", _UNAVAILABLE, "ok"),
    ],
)
def test_redirect_to_the_sites_error_page_is_not_found(
    path: str, landing: str, title: str, body: str, status: str
) -> None:
    origin = "https://example-forum.com"
    html = f"<title>{title}</title><main>{body}</main>".encode()
    raw = RawResource(origin + path, origin + landing, 200, {}, html, datetime.now(UTC))
    doc = read_plain(raw, ScrapeOptions())
    assert doc.status == status
    if status == "not_found":
        assert doc.block and doc.block.kind == "error_redirect"
        assert origin + landing in doc.block.evidence and not doc.markdown
    # A copy cached as a page before this rule is read again (router cache reuse).
    page = Document(
        url=raw.url,
        final_url=raw.final_url,
        status="ok",
        content_type="html",
        title=title,
        markdown=body,
        stats=DocStats(words=30),
        fetched_at=raw.fetched_at,
    )
    assert stale_page_verdict(page) is (status == "not_found")


def test_full_home_page_at_server_error_cannot_satisfy_the_requested_product() -> None:
    verdict = detect(
        500,
        {},
        "https://example-forum.com/",
        "Our store",
        "Our home page lists many items. " * 100,
        "",
        requested_url="https://example-forum.com/products/lamp",
    )
    assert verdict.status == "not_found" and verdict.block and verdict.block.kind == "home_redirect"
