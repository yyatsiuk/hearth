"""A line to Chrome that is open and says nothing neither holds a read nor stays in use."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error
from websockets.asyncio.server import ServerConnection, serve

from hearth.engine.browser.reader_world import reader_world
from hearth.engine.snapshot import direct_line
from hearth.engine.snapshot.direct_line import DirectLine, open_line, reach
from hearth.engine.snapshot.page import capture
from tests.support.relay import Relay

ANSWERS: dict[str, dict[str, Any]] = {
    "Target.attachToTarget": {"sessionId": "tab-1"},
    "Page.getFrameTree": {"frameTree": {"frame": {"id": "main"}}},
    "Page.createIsolatedWorld": {"executionContextId": 1},
}


async def _chrome(socket: ServerConnection) -> None:
    async for text in socket:
        asked = json.loads(text)
        if asked["method"] == "DOMSnapshot.captureSnapshot":
            continue  # a page that takes its time
        await socket.send(
            json.dumps({"id": asked["id"], "result": ANSWERS.get(asked["method"], {})})
        )


@pytest.fixture
async def relay() -> AsyncIterator[Relay]:
    async with serve(_chrome, "127.0.0.1", 0) as server:
        relay = Relay(next(iter(server.sockets)).getsockname()[1])
        async with relay.serve():
            yield relay


async def _line(relay: Relay) -> tuple[DirectLine, Any]:
    line = await open_line(f"ws://127.0.0.1:{relay.port}/devtools/browser/one")
    assert line is not None
    page = Mock(close=AsyncMock())
    reach(page, line, "target-1")
    return line, page


@pytest.mark.parametrize("step", ["capture", "settle"])
async def test_a_silent_line_does_not_outlive_the_deadline(relay: Relay, step: str) -> None:
    line, page = await _line(relay)

    async def read() -> None:
        async with asyncio.timeout(0.5):
            if step == "capture":
                asyncio.get_running_loop().call_later(0.2, relay.silence)
                await capture(page, "https://example.test/")
            async with reader_world(page) as world:
                relay.silence()
                await world.session.send("Runtime.evaluate", {"expression": "1"})

    started = time.monotonic()
    task = asyncio.create_task(read())
    done, _ = await asyncio.wait({task}, timeout=5)
    task.cancel()
    assert done, "the read hangs on its own clean-up"
    assert isinstance(task.exception(), TimeoutError)
    assert time.monotonic() - started < 1.5
    await line.close()


async def test_a_silent_line_is_cut_and_its_tabs_closed(
    relay: Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(direct_line, "_BEAT_S", 0.1, raising=False)
    monkeypatch.setattr(direct_line, "_SILENT_S", 0.5, raising=False)
    line, page = await _line(relay)
    await asyncio.sleep(1)
    assert line.is_open, "a line that answers stays"
    relay.silence()
    with pytest.raises(Error, match="has been closed"):
        await asyncio.wait_for(line.attach("target-1"), 5)
    await asyncio.sleep(0)
    assert not line.is_open
    page.close.assert_awaited_once()


async def test_a_slow_page_does_not_cut_the_line(
    relay: Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(direct_line, "_BEAT_S", 0.1, raising=False)
    monkeypatch.setattr(direct_line, "_SILENT_S", 0.5, raising=False)
    line, _ = await _line(relay)
    session = await line.attach("target-1")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(session.send("DOMSnapshot.captureSnapshot"), 1.5)
    assert line.is_open
    await line.close()


async def test_closing_does_not_wait_for_a_silent_chrome(relay: Relay) -> None:
    line, _ = await _line(relay)
    relay.silence()
    started = time.monotonic()
    await line.close()
    assert time.monotonic() - started < 1.5
