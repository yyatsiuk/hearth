"""Local Chrome redirects use the same host admission as direct HTTP requests."""

import asyncio
import contextlib
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import pytest
from tests.support.engine_defaults import NullCache

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope

pytestmark = pytest.mark.browser


@pytest.fixture
def admission_site() -> Iterator[tuple[str, list[tuple[str, float]]]]:
    starts: list[tuple[str, float]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            starts.append((path, time.monotonic()))
            if path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/final")
                self.end_headers()
                return
            body = (
                "<title>Admission fixture</title><main><h1>Admission fixture</h1><p>"
                + "The fixture retains useful content while its request waits for admission. " * 20
                + "</p></main>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://localhost:{server.server_port}", starts
    server.shutdown()
    server.server_close()
    thread.join()


async def test_browser_redirects_serialize_destination_through_context_shutdown(
    admission_site: tuple[str, list[tuple[str, float]]],
) -> None:
    origin, starts = admission_site
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        ),
        policy=(HostPolicy(host="127.0.0.1", max_concurrency=1, min_interval_s=0.6),),
    )
    gate = PolicyGate(settings)
    finished: list[float] = []
    async with Engine(settings, gate=gate, cache=NullCache()) as engine:

        async def scrape(number: int) -> None:
            doc = await engine.scrape(f"{origin}/redirect/{number}", ScrapeOptions(timeout_s=15))
            assert doc.status == "ok", doc.error
            finished.append(time.monotonic())

        await asyncio.gather(scrape(1), scrape(2))
    final_starts = [stamp for path, stamp in starts if path == "/final"]
    assert len(final_starts) == 2
    assert final_starts[1] - final_starts[0] >= 0.58
    assert final_starts[1] >= finished[0] - 0.05
    assert gate._active["127.0.0.1"] == 0


async def test_browser_bulk_redirect_wait_preserves_budget_and_cancellation_releases_slot(
    admission_site: tuple[str, list[tuple[str, float]]],
) -> None:
    origin, starts = admission_site
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        ),
        policy=(HostPolicy(host="127.0.0.1", max_concurrency=1),),
    )
    gate = PolicyGate(settings)
    target = origin.replace("localhost", "127.0.0.1") + "/final"
    async with Engine(settings, gate=gate, cache=NullCache()) as engine:
        async with engine.browser.page():
            pass  # Warm Chrome so this test measures request admission, not process startup.
        async with gate.slot(target):
            with request_scope("batch"):
                queued = asyncio.create_task(
                    engine.scrape(origin + "/redirect/queued", ScrapeOptions(timeout_s=1.5))
                )
            await asyncio.sleep(1.8)
            assert "/final" not in [path for path, _ in starts]
            assert not queued.done()
        result = await queued
        assert result.status == "ok", result.error
        async with gate.slot(target):
            with request_scope("batch"):
                cancelled = asyncio.create_task(engine.scrape(origin + "/redirect/cancelled"))
            await asyncio.sleep(0.3)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
        assert gate._active["127.0.0.1"] == 0
        async with asyncio.timeout(5):
            assert (await engine.scrape(target)).status == "ok"
