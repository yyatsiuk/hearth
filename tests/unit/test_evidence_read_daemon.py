"""`/v1/evidence-read` through a real server: the deadline and a caller that goes away."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpx
import pytest
import uvicorn

import hearth.daemon.app as app_module
from hearth.config import PolicySettings, Settings
from hearth.models import Document, ScrapeOptions
from hearth.tools.requests import SPARES_HEADER, EvidenceRead
from tests.support.fake_engine import page

URLS = [f"https://docs.example.com/{name}" for name in ("a", "b", "c")]


class Engine:
    """Pages that never finish unless named fast; records what was cancelled."""

    def __init__(self, fast: tuple[str, ...] = (), blocked: tuple[str, ...] = ()) -> None:
        self.fast, self.blocked = fast, blocked
        self.started: list[str] = []
        self.cancelled: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.started.append(url)
        if url in self.fast:
            return page(url, text="Fast page")
        if url in self.blocked:
            return page(url).model_copy(update={"status": "blocked", "markdown": ""})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.append(url)
            raise
        raise AssertionError("unreachable")

    async def close(self) -> None:
        return None


@asynccontextmanager
async def daemon(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> AsyncIterator[Path]:
    monkeypatch.setattr(app_module, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_module, "configure_logging", lambda *args: logging.getLogger("test"))
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    socket = Path(os.environ["HEARTH_HOME"]) / "evidence.sock"
    server = uvicorn.Server(
        uvicorn.Config(app_module.create_app(settings, lambda: None), uds=str(socket))
    )
    serving = asyncio.create_task(server.serve())
    assert await eventually(lambda: server.started, 5)
    try:
        yield socket
    finally:
        server.should_exit = True
        await serving


def client(socket: Path) -> httpx.AsyncClient:
    transport = httpx.AsyncHTTPTransport(uds=str(socket))
    return httpx.AsyncClient(transport=transport, base_url="http://hearth", timeout=30)


async def eventually(check: Callable[[], bool], seconds: float = 1.0) -> bool:
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


async def test_a_caller_that_goes_away_stops_every_read_of_its_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = Engine()
    async with daemon(monkeypatch, engine) as socket:
        async with client(socket) as http:
            body = {"cwd": str(tmp_path), "urls": URLS, "pages": 3, "wait_s": 20}
            post = asyncio.create_task(http.post("/v1/evidence-read", json=body))
            assert await eventually(lambda: len(engine.started) == 3)
            post.cancel()  # the caller gives up: its connection closes
            with suppress(asyncio.CancelledError):
                await post
        # Within a second, and long before the call's 20 s, every read was stopped.
        assert await eventually(lambda: sorted(engine.cancelled) == URLS)


@pytest.mark.slow
async def test_the_reply_comes_at_the_deadline_with_the_pages_that_were_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = Engine(fast=(URLS[0],))
    async with daemon(monkeypatch, engine) as socket, client(socket) as http:
        began = time.monotonic()
        body = {"cwd": str(tmp_path), "urls": URLS, "pages": 2, "wait_s": 1}
        response = await http.post("/v1/evidence-read", json=body)
        took = time.monotonic() - began
        reply = EvidenceRead.model_validate(response.json())
        # The stuck read was cancelled when the reply went out, not after it.
        assert engine.cancelled == [URLS[1]]
    assert took < 1.0, took
    first, second, third = reply.pages
    assert first.document and first.document.ok and first.read_ms is not None
    assert second.document and second.document.block and second.document.block.kind == "timeout"
    assert third.document is None and engine.started == URLS[:2]


async def test_only_a_client_that_quotes_every_reading_gets_spares(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    urls = [f"https://docs.example.com/{name}" for name in ("a", "b", "c", "d")]
    engine = Engine(fast=(urls[0], urls[2]), blocked=(urls[1],))
    body = {"cwd": str(tmp_path), "urls": urls, "pages": 2, "wait_s": 3}
    async with daemon(monkeypatch, engine) as socket, client(socket) as http:
        # A client from before spare reads renders the first five readings: as before, the
        # blocked page is not replaced.
        before = EvidenceRead.model_validate(
            (await http.post("/v1/evidence-read", json=body)).json()
        )
        assert engine.started == urls[:2]
        engine.started.clear()
        headers = {SPARES_HEADER: "1"}
        reply = await http.post("/v1/evidence-read", json=body, headers=headers)
        after = EvidenceRead.model_validate(reply.json())
        assert engine.started == urls[:3]
    assert [p.document.status if p.document else None for p in before.pages] == [
        "ok",
        "blocked",
        None,
        None,
    ]
    assert [p.document.status if p.document else None for p in after.pages] == [
        "ok",
        "blocked",
        "ok",
        None,
    ]
