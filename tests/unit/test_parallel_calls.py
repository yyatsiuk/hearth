"""An agent runs the read-only calls of one message side by side; they must hold together."""

import asyncio
import json
import os
import threading
import time
from pathlib import Path

import httpx
import pytest

from hearth.config import LibrarySettings, PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon import client
from hearth.engine.direct.client import DirectClient
from hearth.engine.router import Engine
from hearth.library import layout, maintain
from hearth.mcp import server as mcp_server
from hearth.ports import DocumentCache, Gatekeeper
from hearth.tools.requests import Health
from tests.support.session_stdio import stdio_server

# Each call takes a second in the daemon's place; the real server does everything else.
_SLOW_CALLS = """
import asyncio
from hearth.daemon import one_shot
from hearth.tools.reply import Reply

async def slow(name, call):
    await asyncio.sleep(1.0)
    return Reply(text=call.arguments["url"])

one_shot.reply_once = slow
from hearth.mcp.server import main
main("core")
"""


@pytest.mark.slow
async def test_the_stdio_server_runs_overlapping_calls_together(tmp_path: Path) -> None:
    env = {**os.environ, "HEARTH_HOME": str(tmp_path / "home")}
    async with stdio_server(env, tmp_path, launcher=_SLOW_CALLS) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        # The first call also pays for loading the client; it is not timed.
        await session.request("tools/call", name="scrape", arguments={"url": "warm"})

        started = time.monotonic()
        for i in range(3):
            params = {"name": "scrape", "arguments": {"url": f"page-{i}"}}
            await session.send("tools/call", id=100 + i, params=params)
        replies = [await session.receive() for _ in range(3)]
        took = time.monotonic() - started

    assert {reply["id"] for reply in replies} == {100, 101, 102}
    assert {reply["result"]["content"][0]["text"] for reply in replies} == {
        "page-0",
        "page-1",
        "page-2",
    }
    assert took < 2.5, f"three one-second calls took {took:.1f} s"


async def test_calls_that_arrive_together_still_keep_a_hosts_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    active: list[int] = [0]
    peaks: list[int] = []
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True,
            default_max_concurrency=2,
            default_min_interval_s=0,
            default_jitter_s=0,
        )
    )

    async def download(request: httpx.Request) -> httpx.Response:
        # The real transport reports this; until then the gate starts no other read of the host.
        await request.extensions["trace"]("http11.send_request_headers.complete", {})
        active[0] += 1
        peaks.append(active[0])
        await asyncio.sleep(0.2)
        active[0] -= 1
        return httpx.Response(200, content=b"Notes.\n", headers={"Content-Type": "text/plain"})

    def engine(settings: Settings, *, cache: DocumentCache, gate: Gatekeeper) -> Engine:
        direct = DirectClient(gate, transport=httpx.MockTransport(download))
        return Engine(settings, cache=cache, gate=gate, direct=direct)

    monkeypatch.setattr(daemon, "create_engine", engine)
    app = daemon.create_app(settings, lambda: None)

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    def connect(self: client.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        )

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(client.ServiceClient, "__init__", connect)
    async with app.router.lifespan_context(app):
        replies = await asyncio.gather(
            *(
                mcp_server.server.call_tool("scrape", {"url": f"http://127.0.0.1:8000/{i}.txt"})
                for i in range(6)
            )
        )

    assert all("Notes." in reply.content[0].text for reply in replies)
    assert len(peaks) == 6 and max(peaks) == 2


def test_library_commands_run_together_without_deleting_under_each_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for stamp in ("20260101-000000", "20260201-000000"):
        directory = tmp_path / "docs" / "docs.example" / f"guide--{stamp}"
        directory.mkdir(parents=True)
        record = {"root": "https://docs.example/guide/", "refreshed_at": 1.0}
        (directory / "mirror.json").write_text(json.dumps(record), encoding="utf-8")
        (directory / "index.json").write_text('{"done": true}', encoding="utf-8")
    remove = layout.remove_tree

    def slow_remove(path: Path) -> None:
        time.sleep(0.1)  # Long enough for every caller to have chosen the same old copy.
        remove(path)

    monkeypatch.setattr(layout, "remove_tree", slow_remove)
    start = threading.Barrier(3)
    failures: list[Exception] = []

    def command() -> None:
        start.wait()
        try:
            maintain(tmp_path, LibrarySettings())
        except OSError as exc:
            failures.append(exc)

    threads = [threading.Thread(target=command) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert [p.name for p in (tmp_path / "docs" / "docs.example").iterdir()] == [
        "guide--20260201-000000"
    ]
