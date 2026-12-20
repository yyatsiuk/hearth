"""Retry-After asks for a wait on 429, an error or a redirect, never on a 2xx (RFC 9110 10.2.3).

Reddit sends `retry-after: 0` on its ordinary 200 pages and on its 301 and 302 redirects
(seen 2026-12-19); every reader that took the header alone as a rate limit refused Reddit.
"""

import asyncio
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import playwright
import pytest

from hearth.config import Settings
from hearth.engine.browser.fetch import _refused_response
from hearth.engine.direct.client import DirectClient, RawResource, public_rate_limit
from hearth.engine.direct.public_html_http import read_response
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import asks_to_wait
from hearth.request_context import PUBLIC_REFUSALS
from tests.support.engine_defaults import SchemeGate


def _header(retry: str | None) -> str | None:
    """`later` and `earlier` become HTTP dates an hour away, so test ids stay stable."""
    hours = {"later": 1, "earlier": -1}.get(retry or "")
    if hours is None:
        return retry
    return format_datetime(datetime.now(UTC) + timedelta(hours=hours), usegmt=True)


def test_the_extension_reads_a_page_whose_retry_after_asks_for_no_wait() -> None:
    # The Playwright wheel includes Node on machines without a separate install.
    node = shutil.which("node") or Path(playwright.__file__).parent / "driver/node"
    script = Path(__file__).parents[1] / "support/connected_rate_limit.mjs"
    subprocess.run([node, script], check=True, capture_output=True, text=True, encoding="utf-8")


@pytest.mark.parametrize(
    ("status", "retry", "limited"),
    [
        (200, "0", False),
        (200, "120", False),
        (204, "later", False),
        (301, "0", False),
        (302, "earlier", False),
        (302, "soon", False),
        (302, "60", True),
        (307, "later", True),
        (429, None, True),
        (429, "0", True),
        (503, "30", True),
        (503, "0", True),
        (503, None, False),
        # GitHub's secondary rate limit answers 403 with Retry-After.
        (403, "60", True),
    ],
)
def test_a_response_asks_to_wait_by_status_and_retry_after(
    status: int, retry: str | None, limited: bool
) -> None:
    retry = _header(retry)
    assert asks_to_wait(status, retry) is limited
    headers = {"retry-after": retry} if retry is not None else {}
    assert public_rate_limit(status, headers) is limited
    assert _refused_response(status, headers) is (limited or status in PUBLIC_REFUSALS)


def test_the_public_route_reads_a_200_page_with_retry_after_zero() -> None:
    now = datetime.now(UTC)
    url = "https://example.com/r/thread"
    body = b"<html><body><main><h1>Thread</h1><p>" + b"A readable reply. " * 40 + b"</p></main>"
    raw = RawResource(url, url, 200, {"retry-after": "0", "content-type": "text/html"}, body, now)
    document = read_response(raw, ScrapeOptions())
    assert document is None or (document.block is None and "retry_after" not in document.meta)


async def test_the_direct_client_follows_a_redirect_that_asks_for_no_wait() -> None:
    async def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a.txt":
            return httpx.Response(301, headers={"location": "/b.txt", "retry-after": "0"})
        return httpx.Response(200, headers={"retry-after": "0"}, content=b"Readable text")

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(transport)) as client:
        raw = await client.fetch("https://example.com/a.txt", timeout=5)
    assert raw.status == 200 and raw.final_url == "https://example.com/b.txt"


async def test_a_2xx_retry_after_pauses_no_host_but_a_redirect_wait_does() -> None:
    gate = PolicyGate(Settings(), clock=lambda: 100.0)
    deadline = asyncio.get_running_loop().time() + 30
    page, moved = "https://example-forum.com/a", "https://example-forum.com/b"
    for wait in ("0", "120"):
        gate.record_cooldown(page, wait, http_status=200)
    assert gate.cooldown_past(page, deadline) is None
    gate.record_cooldown(moved, "120", http_status=302)
    assert gate.cooldown_past(moved, deadline) is not None
