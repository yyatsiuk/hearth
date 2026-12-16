"""Synthetic local crawl site and server-side request observations."""

import asyncio
import json
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path
from statistics import median
from threading import Lock, Thread
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Route

from hearth.engine.browser.cdp_targets import Session
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.fetch import BrowserFetch
from hearth.models import CrawlResult
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission


@dataclass(frozen=True)
class RequestSample:
    path: str
    started_s: float
    finished_s: float
    status: int


class RequestLog:
    def __init__(self) -> None:
        self._lock = Lock()
        self._samples: tuple[RequestSample, ...] = ()

    def record(self, sample: RequestSample) -> None:
        with self._lock:
            self._samples = (*self._samples, sample)

    def snapshot(self) -> tuple[RequestSample, ...]:
        with self._lock:
            return tuple(sorted(self._samples, key=lambda sample: sample.started_s))


def delayed_marker(index: int) -> str:
    return f"Delayed benchmark content for page {index:03d} is fully rendered."


def page_html(index: int, pages: int) -> bytes:
    links = (
        " ".join(f'<a href="/page/{other:03d}">Page {other:03d}</a>' for other in range(1, pages))
        if index == 0
        else '<a href="/page/000">Index</a>'
    )
    content = (
        "This synthetic documentation page explains a local benchmark. Every request stays "
        "on the loopback fixture server. The reader must preserve useful paragraphs, follow "
        "ordinary document links, and save each result once. Request timing is measured by "
        "the server rather than inferred from client task creation. A separate process sample "
        "measures the memory of the browser owned by this run."
    )
    delayed = ""
    if index % 5 == 0:
        # A visible skeleton section exercises the existing delayed-content settle path.
        delayed = (
            '<section style="min-height:950px"><h2>Delayed material</h2>'
            '<p id="delayed">Loading documentation section...</p></section>'
            '<script>setTimeout(() => {document.getElementById("delayed").textContent = '
            + json.dumps(delayed_marker(index))
            + ";}, 600);</script>"
        )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>Benchmark page {index:03d}</title>"
        '<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/'
        '2000/svg%22/%3E"><style>body{font:16px sans-serif;margin:24px;max-width:1000px}'
        "a{display:inline-block;margin:3px}</style></head><body><main>"
        f"<h1>Benchmark page {index:03d}</h1><p>{content}</p>{delayed}"
        f"<section><h2>Related pages</h2>{links}</section></main></body></html>"
    ).encode()


def _handler(pages: int, requests: RequestLog) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            started = time.monotonic()
            path = urlsplit(self.path).path
            index = int(path.rsplit("/", 1)[1]) if path.startswith("/page/") else -1
            status, content_type = 200, "text/html; charset=utf-8"
            if path == "/robots.txt":
                body, content_type = b"User-agent: *\nAllow: /\n", "text/plain"
            elif 0 <= index < pages:
                body = page_html(index, pages)
            else:
                status, body = 404, b"Unknown benchmark resource"
            # Deterministic 50-200 ms response latency, with no external resources.
            time.sleep((50 + max(index, 0) * 37 % 151) / 1000)
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            finally:
                requests.record(RequestSample(path, started, time.monotonic(), status))

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


@contextmanager
def benchmark_site(pages: int) -> Iterator[tuple[str, RequestLog]]:
    requests = RequestLog()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(pages, requests))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def request_metrics(
    samples: tuple[RequestSample, ...], *, interval_floor_s: float, concurrency_cap: int
) -> dict[str, object]:
    """Check every HTTP request, including robots and any unexpected resources."""
    ordered = sorted(samples, key=lambda sample: sample.started_s)
    gaps = [b.started_s - a.started_s for a, b in pairwise(ordered)]
    events = sorted(
        event for sample in ordered for event in ((sample.started_s, 1), (sample.finished_s, -1))
    )
    active = peak = 0
    for _, change in events:
        active += change
        peak = max(peak, active)
    # Admission spacing alone does not prove that requests reach the server politely.
    violations = tuple(gap for gap in gaps if gap < interval_floor_s)
    return {
        "http_requests": len(samples),
        "min_start_gap_s": min(gaps, default=None),
        "peak_server_concurrency": peak,
        "interval_floor_s": interval_floor_s,
        "concurrency_cap": concurrency_cap,
        "arrival_tolerance_s": 0,
        "start_gap_violations": violations,
        "caps_passed": not violations and peak <= concurrency_cap,
        "requests": [asdict(sample) for sample in ordered],
    }


@contextmanager
def request_trace(home: Path, enabled: bool) -> Iterator[None]:
    """Optional local diagnostic wrappers; never changes production admission decisions."""
    if not enabled:
        yield
        return
    events: list[dict[str, Any]] = []
    requests: dict[tuple[int, str], tuple[str, str]] = {}
    start = PolicyGate._start
    route_continue = Route.continue_
    handle = BrowserFetch._handle
    send = CDPSession.send
    sent = BrowserFetch._request_sent
    response = BrowserFetch._response_received
    enter = BrowserFetch.__aenter__
    network_urls: dict[tuple[int, str], str] = {}

    def record(event: str, **fields: Any) -> None:
        events.append({"time_s": time.monotonic(), "event": event, **fields})

    async def gate_start(
        gate: PolicyGate, url: str, host: str, condition: asyncio.Condition
    ) -> Admission:
        record("gate_wait", url=url)
        admission = await start(gate, url, host, condition)
        record("gate_grant", url=url, last_start_s=gate._last_start.get(host))
        return admission

    async def continue_route(route: Route, **kwargs: Any) -> None:
        record("route_continue_before", url=route.request.url)
        await route_continue(route, **kwargs)
        record("route_continue_after", url=route.request.url)

    async def handle_request(fetch: BrowserFetch, event: dict[str, Any], session: Session) -> None:
        url = event.get("request", {}).get("url", "")
        stage = "response" if "responseStatusCode" in event else "request"
        requests[id(session), event["requestId"]] = (url, stage)
        record("fetch_paused", url=url, stage=stage, request_id=event["requestId"])
        await handle(fetch, event, session)

    async def cdp_send(
        session: CDPSession, method: str, params: dict[str, Any] | None = None
    ) -> Any:
        fields: dict[str, Any] | None = None
        if method == "Fetch.continueRequest" and params is not None:
            request_id = params["requestId"]
            url, stage = requests.get((id(session), request_id), ("unknown", "unknown"))
            fields = {"url": url, "stage": stage, "request_id": request_id}
            record("cdp_continue_before", **fields)
        result = await send(session, method, params)
        if fields is not None:
            record("cdp_continue_after", **fields)
        return result

    def network_sent(fetch: BrowserFetch, event: dict[str, Any]) -> None:
        network_urls[id(fetch), event["requestId"]] = event.get("request", {}).get("url", "")
        record(
            "network_request",
            url=event.get("request", {}).get("url"),
            request_id=event["requestId"],
            cdp_timestamp_s=event.get("timestamp"),
        )
        sent(fetch, event)

    def network_response(fetch: BrowserFetch, event: dict[str, Any]) -> None:
        details = event.get("response", {})
        timing = details.get("timing", {})
        record(
            "network_response",
            url=details.get("url"),
            request_id=event["requestId"],
            timing={key: timing.get(key) for key in ("requestTime", "sendStart", "sendEnd")},
        )
        response(fetch, event)

    async def enter_fetch(fetch: BrowserFetch) -> BrowserFetch:
        result = await enter(fetch)
        assert fetch.session is not None

        def request_extra(event: dict[str, Any]) -> None:
            record(
                "request_extra",
                url=network_urls.get((id(fetch), event["requestId"])),
                request_id=event["requestId"],
                connect_timing=event.get("connectTiming"),
            )

        fetch.session.on("Network.requestWillBeSentExtraInfo", request_extra)
        return result

    try:
        with ExitStack() as patches:
            for owner, name, replacement in (
                (PolicyGate, "_start", gate_start),
                (Route, "continue_", continue_route),
                (BrowserFetch, "_handle", handle_request),
                (CDPSession, "send", cdp_send),
                (BrowserFetch, "_request_sent", network_sent),
                (BrowserFetch, "_response_received", network_response),
                (BrowserFetch, "__aenter__", enter_fetch),
            ):
                patches.enter_context(patch.object(owner, name, replacement))
            yield
    finally:
        (home / "request-trace.json").write_text(
            json.dumps(events, indent=2) + "\n", encoding="utf-8"
        )


@dataclass(frozen=True)
class MemorySample:
    elapsed_s: float
    rss_mib: float
    processes: int
    active_tabs: int


async def chrome_memory(manager: ChromeManager, started: float) -> MemorySample | None:
    root_pid = manager._pid
    if root_pid is None:
        return None
    process = await asyncio.create_subprocess_exec(
        "/bin/ps", "-axo", "pid=,ppid=,rss=", stdout=asyncio.subprocess.PIPE
    )
    output, _ = await process.communicate()
    if process.returncode:
        raise RuntimeError("Could not sample owned Chrome process memory")
    rows = tuple(tuple(map(int, line.split())) for line in output.decode().splitlines())
    owned = {root_pid}
    while descendants := {pid for pid, parent, _ in rows if parent in owned} - owned:
        owned |= descendants
    rss = sum(rss for pid, _, rss in rows if pid in owned)
    return MemorySample(time.monotonic() - started, rss / 1024, len(owned), manager._active)


async def sample_memory(manager: ChromeManager, stopped: asyncio.Event) -> tuple[MemorySample, ...]:
    samples: tuple[MemorySample, ...] = ()
    started = time.monotonic()
    while not stopped.is_set():
        sample = await chrome_memory(manager, started)
        if sample is not None:
            samples = (*samples, sample)
        try:
            await asyncio.wait_for(stopped.wait(), timeout=0.2)
        except TimeoutError:
            continue
    return samples


def check_documents(result: CrawlResult, pages: int) -> dict[str, object]:
    expected = {f"/page/{index:03d}" for index in range(pages)}
    actual = [urlsplit(page.url).path for page in result.pages]
    failures = [page.model_dump() for page in result.pages if page.status != "ok" or not page.file]
    delayed_missing: list[str] = []
    for page in result.pages:
        index = int(urlsplit(page.url).path.rsplit("/", 1)[1])
        if index % 5 == 0 and (
            not page.file
            or delayed_marker(index)
            not in (Path(result.out_dir) / page.file).read_text(encoding="utf-8")
        ):
            delayed_missing.append(page.url)
    return {
        "pages": len(result.pages),
        "expected_pages": pages,
        "all_pages_once": len(actual) == pages and set(actual) == expected,
        "failures": failures,
        "delayed_pages": len(range(0, pages, 5)),
        "delayed_missing": delayed_missing,
        "documents_passed": (
            result.done
            and len(actual) == pages
            and set(actual) == expected
            and not failures
            and not delayed_missing
        ),
    }


def memory_metrics(samples: tuple[MemorySample, ...]) -> dict[str, object]:
    return {
        "scope": "owned Chrome PID and descendants; sum of RSS, shared pages may be counted twice",
        "sample_period_s": 0.2,
        "samples": len(samples),
        "peak_rss_mib": max((sample.rss_mib for sample in samples), default=None),
        "median_rss_mib": median(sample.rss_mib for sample in samples) if samples else None,
        "peak_active_tabs": max((sample.active_tabs for sample in samples), default=None),
        "available": bool(samples),
    }
