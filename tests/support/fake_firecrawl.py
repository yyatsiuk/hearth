"""Local Firecrawl-shaped server; every response and credential is synthetic."""

import asyncio
import inspect
import json
import ssl
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

import httpx

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.config.fallback import FirecrawlSettings
from hearth.fallback.credits import CreditLedger
from hearth.models import BlockInfo, Document
from hearth.policy.gate import PolicyGate

KEY = "synthetic-test-api-key-never-real"
URL = "https://example.com/article"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 15, tzinfo=UTC).timestamp()
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


class LocalPeer:
    def get_extra_info(self, name: str) -> tuple[str, int] | None:
        return ("127.0.0.1", 80) if name == "server_addr" else None


def mock_response(*, credits: object = 1) -> httpx.Response:
    return httpx.Response(
        200, json=response(credits=credits), extensions={"network_stream": LocalPeer()}
    )


def scrape_transport(
    respond: Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]],
) -> httpx.MockTransport:
    """These scrape-specific fixtures have no account balance service."""

    async def receive(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v2/team/credit-usage":
            return httpx.Response(404, extensions={"network_stream": LocalPeer()})
        result = respond(request)
        return await result if inspect.isawaitable(result) else result

    return httpx.MockTransport(receive)


def blocked() -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status="blocked",
        block=BlockInfo(kind="http_403", evidence="HTTP 403", suggestion="Use your own browser."),
        fetched_at=datetime.now(UTC),
    )


def response(
    *, credits: object = 1, markdown: object = "# Recovered\n\nUseful content."
) -> dict[str, Any]:
    return {
        "success": True,
        "data": {
            "markdown": markdown,
            "metadata": {
                "statusCode": 200,
                "title": "Recovered article",
                "sourceURL": "http://127.0.0.1/untrusted-provider-redirect",
                "creditsUsed": credits,
                "Authorization": KEY,
            },
        },
    }


def ledger(tmp_path: Path) -> CreditLedger:
    now = [1_800_000_000.0]

    async def sleep(delay: float) -> None:
        now[0] += delay

    return CreditLedger(tmp_path / "credits.db", clock=lambda: now[0], sleep=sleep)


def settings(url: str, cap: int = 200) -> FirecrawlSettings:
    return FirecrawlSettings(
        credentials="env:HEARTH_TEST_FIRECRAWL_KEY", api_url=url, monthly_credit_cap=cap
    )


def api_gate(*, denied: bool = False, delays: list[float] | None = None) -> PolicyGate:
    now = [0.0]

    async def sleep(delay: float) -> None:
        if delays is not None:
            delays.append(delay)
            await asyncio.sleep(0.08)
        else:
            await asyncio.sleep(0)
        now[0] += delay

    return PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            ),
            policy=(
                HostPolicy(
                    host="127.0.0.1", deny=denied, note=KEY, max_concurrency=1, min_interval_s=0
                ),
            ),
        ),
        clock=lambda: now[0],
        sleep=sleep,
    )


@dataclass(frozen=True)
class Reply:
    body: object
    status: int = 200
    delay_s: float = 0
    headers: tuple[tuple[str, str], ...] = ()
    disconnect: bool = False


@dataclass(frozen=True)
class RecordedRequest:
    path: str
    body: bytes
    authorization: str | None


class FakeFirecrawl:
    def __init__(self, replies: tuple[Reply, ...]) -> None:
        self._replies = replies
        self._requests: tuple[RecordedRequest, ...] = ()
        self._lock = Lock()
        self.url = ""
        self.received = Event()
        self.active = 0
        self.peak_active = 0
        self.usage_replies: tuple[Reply, ...] = ()
        self.usage_requests: tuple[RecordedRequest, ...] = ()

    @property
    def requests(self) -> tuple[RecordedRequest, ...]:
        with self._lock:
            return self._requests

    def reply(self, request: RecordedRequest) -> Reply:
        with self._lock:
            index = len(self._requests)
            self._requests = (*self._requests, request)
            self.received.set()
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
            return (
                self._replies[index]
                if index < len(self._replies)
                else Reply({"success": False}, 500)
            )

    def finished(self) -> None:
        with self._lock:
            self.active -= 1


_SCRAPE_FIELDS = {"url", "formats", "onlyMainContent", "storeInCache", "parsers"}
_PDF_FIELDS = {"type", "mode", "maxPages"}


def _valid_parser(parser: object) -> bool:
    # The documented v2 shapes: "pdf", "image" or {"type": "pdf", "mode": ..., "maxPages": n}.
    if parser in ("pdf", "image"):
        return True
    if not isinstance(parser, dict) or parser.get("type") != "pdf" or set(parser) - _PDF_FIELDS:
        return False
    pages = parser.get("maxPages", 1)
    return parser.get("mode", "auto") in {"fast", "auto", "ocr"} and (
        type(pages) is int and pages > 0
    )


def valid_scrape_body(body: bytes) -> bool:
    try:
        request = json.loads(body)
    except ValueError:
        return False
    parsers = request.get("parsers", ["pdf", "image"]) if isinstance(request, dict) else None
    return (
        isinstance(request, dict)
        and not set(request) - _SCRAPE_FIELDS
        and isinstance(request.get("url"), str)
        and request.get("formats") == ["markdown"]
        and isinstance(parsers, list)
        and all(_valid_parser(parser) for parser in parsers)
    )


def _handler(fake: FakeFirecrawl) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            request = RecordedRequest(self.path, b"", self.headers.get("Authorization"))
            with fake._lock:
                index = len(fake.usage_requests)
                fake.usage_requests = (*fake.usage_requests, request)
                reply = (
                    fake.usage_replies[index]
                    if index < len(fake.usage_replies)
                    else Reply({"success": False}, 404)
                )
            body = json.dumps(reply.body).encode()
            self.send_response(reply.status)
            self.send_header("Content-Length", str(len(body)))
            for key, value in reply.headers:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            request = RecordedRequest(
                self.path,
                self.rfile.read(int(self.headers.get("Content-Length", "0"))),
                self.headers.get("Authorization"),
            )
            reply = fake.reply(request)
            if not valid_scrape_body(request.body):
                reply = Reply({"success": False, "error": "Bad Request"}, 400)
            try:
                if reply.disconnect:
                    self.close_connection = True
                    return
                body = (
                    reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
                )
                time.sleep(reply.delay_s)
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.send_response(reply.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    for key, value in reply.headers:
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(body)
            finally:
                fake.finished()

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


@contextmanager
def fake_firecrawl(
    *replies: Reply, ssl_context: ssl.SSLContext | None = None
) -> Iterator[FakeFirecrawl]:
    fake = FakeFirecrawl(replies)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(fake))
    if ssl_context is not None:
        server.socket = ssl_context.wrap_socket(server.socket, server_side=True)
    scheme = "https" if ssl_context else "http"
    fake.url = f"{scheme}://127.0.0.1:{server.server_port}/v2/scrape"
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
