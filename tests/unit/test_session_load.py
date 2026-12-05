"""A failed client import keeps an unchanged install usable and exposes its defect."""

import asyncio
import logging
import os
from functools import cache
from unittest.mock import AsyncMock, Mock

import pytest

from hearth.daemon import one_shot
from hearth.mcp import server as mcp
from hearth.tools.reply import Reply


async def test_failed_load_warns_once_and_keeps_lazy_requests(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from hearth.mcp import session_build as builds  # noqa: PLC0415

    build = builds.SessionBuild()
    monkeypatch.setattr(mcp, "session_build", build)
    load = Mock(side_effect=ModuleNotFoundError("No module named 'hearth.missing_client'"))
    monkeypatch.setattr(builds, "_load_client", load)
    send = AsyncMock(return_value=Reply(text="reachable"))
    monkeypatch.setattr(one_shot, "reply_once", send)
    with caplog.at_level(logging.WARNING):
        calls = await asyncio.gather(*(mcp.server.call_tool("library_list", {}) for _ in range(2)))
    assert [call.content[0].text for call in calls] == ["reachable"] * 2
    load.assert_called_once()
    warnings = [record.message for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "hearth.missing_client" in warnings[0]
    send.side_effect = ImportError("missing in this build")
    with pytest.raises(ImportError, match="missing in this build"):
        await mcp.server.call_tool("library_list", {})


@pytest.mark.parametrize("changed", [False, True])
async def test_import_failure_at_either_door(
    monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    from hearth.mcp import session_build as builds  # noqa: PLC0415

    build = builds.SessionBuild()
    monkeypatch.setattr(mcp, "session_build", build)
    await asyncio.wrap_future(build.start())
    if changed:
        monkeypatch.setattr(builds, "build_id", lambda: "updated")
    fault = ImportError("missing at the call site")
    monkeypatch.setattr(one_shot, "reply_once", AsyncMock(side_effect=fault))
    monkeypatch.setattr(mcp, "paths", Mock(side_effect=fault))
    if changed:
        call = await mcp.server.call_tool("library_list", {})
        assert "Reconnect hearth in this session" in call.content[0].text
        expected = mcp.packaged_catalog(mcp.server._tool_set)
        assert [tool.name for tool in await mcp.server.list_tools()] == [
            tool["name"] for tool in expected.tools
        ]
    else:
        with pytest.raises(ImportError, match="missing at the call site"):
            await mcp.server.call_tool("library_list", {})
        with pytest.raises(ImportError, match="missing at the call site"):
            await mcp.server.list_tools()


async def test_list_uses_held_definitions_until_no_catalog_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp.shared.exceptions import MCPError  # noqa: PLC0415

    from hearth.mcp import packaged_catalog as packaged  # noqa: PLC0415
    from hearth.mcp import session_build as builds  # noqa: PLC0415

    build = builds.SessionBuild()
    monkeypatch.setattr(mcp, "session_build", build)
    assert await asyncio.wrap_future(build.start()) == "whole"
    server = mcp._Server("held-catalog")
    previous = mcp.packaged_catalog("all")
    monkeypatch.setattr(server, "_seen", previous)
    monkeypatch.setattr(builds, "build_id", lambda: "updated")
    monkeypatch.setattr(mcp, "packaged_catalog", Mock(side_effect=ImportError("catalog moved")))
    assert [tool.name for tool in await server.list_tools()] == [
        item["name"] for item in previous.tools
    ]
    monkeypatch.setattr(server, "_seen", None)
    assert [tool.name for tool in await server.list_tools()] == [
        item["name"] for item in previous.tools
    ]
    unread = Mock(side_effect=AssertionError("read catalog from the changed install"))
    monkeypatch.setattr(packaged, "declarations", cache(unread))
    assert [tool.name for tool in await server.list_tools()] == ["offers"]
    server.use_tools("core")
    with pytest.raises(MCPError, match="Reconnect hearth in this session"):
        await server.list_tools()


async def test_socket_list_during_loading_uses_only_a_verified_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from threading import Event  # noqa: PLC0415

    from hearth.daemon import client  # noqa: PLC0415
    from hearth.mcp import session_build as builds  # noqa: PLC0415

    build = builds.SessionBuild()
    monkeypatch.setattr(mcp, "session_build", build)
    catalog_once = AsyncMock(side_effect=AssertionError("used a mixed catalog transport"))
    monkeypatch.setattr(client, "catalog_once", catalog_once)
    socket = mcp.paths().socket
    socket.parent.mkdir(parents=True, exist_ok=True)
    socket.touch()

    # Put the update inside discovery. The list starts while it is still loading.
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()

    def discovery() -> None:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=10)

    monkeypatch.setattr(builds, "_load_transport", discovery)
    build.start()
    try:
        await asyncio.wait_for(started.wait(), 10)
        monkeypatch.setattr(builds, "build_id", lambda: "updated")
        listing = asyncio.create_task(mcp.server.list_tools())
        loop.call_soon(release.set)
        assert any(tool.name == "scrape" for tool in await asyncio.wait_for(listing, 10))
        catalog_once.assert_not_awaited()
    finally:
        release.set()


@pytest.mark.parametrize(
    ("reader", "filename"), [("declarations", "catalog.json"), ("hold_layouts", "shops.toml")]
)
@pytest.mark.parametrize("recovers", [False, True], ids=["still-broken", "repaired"])
async def test_packaged_data_retry_keeps_code_whole(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reader: str,
    filename: str,
    recovers: bool,
) -> None:
    from hearth.mcp import session_build as builds  # noqa: PLC0415

    data = builds.declarations()
    readers = {"declarations": Mock(return_value=data), "hold_layouts": Mock(return_value=None)}
    for name, read in readers.items():
        monkeypatch.setattr(builds, name, read)
    error = ValueError("invalid declaration\nat line 3, column 7")
    readers[reader].side_effect = [error, readers[reader].return_value if recovers else error]
    monkeypatch.setattr(builds, "install_changed", lambda: False)

    build = builds.SessionBuild()
    monkeypatch.setattr(mcp, "session_build", build)
    with caplog.at_level(logging.WARNING, logger=builds.__name__):
        builds.hold_catalog()
        assert not caplog.records
        assert all(read.called for read in readers.values())
        assert await asyncio.wrap_future(build.start()) == "whole"

    assert readers[reader].call_count == 2
    warnings = [r.message for r in caplog.records if r.name == builds.__name__]
    if recovers:
        assert not warnings
        tools = await mcp._Server("repaired-catalog").list_tools()
        assert "offers" in [tool.name for tool in tools]
    else:
        assert len(warnings) == 1
        assert f"{filename} (ValueError: invalid declaration at line 3, column 7)" in warnings[0]
        assert len(warnings[0].splitlines()) == 1


async def test_already_buffered_request_delays_restart_eof() -> None:
    # A complete frame can be in the SDK's input buffer when the last write wakes stdin.
    import anyio  # noqa: PLC0415
    from mcp.shared.message import SessionMessage  # noqa: PLC0415
    from mcp.types import JSONRPCRequest, JSONRPCResponse  # noqa: PLC0415

    from hearth.mcp.server import _Drain  # noqa: PLC0415

    wire, sent = anyio.create_memory_object_stream[SessionMessage](1)
    feed, buffered = anyio.create_memory_object_stream[SessionMessage | Exception](1)
    requests, received = anyio.create_memory_object_stream[SessionMessage | Exception](1)
    request = SessionMessage(JSONRPCRequest(jsonrpc="2.0", method="ping", id=7))
    reply = SessionMessage(JSONRPCResponse(jsonrpc="2.0", result={}, id=7))
    read, wake = os.pipe()
    try:
        drain = _Drain(wire, wake)
        drain.notice = "restarting"
        async with feed:
            await feed.send(request)
        relay = asyncio.create_task(drain.accept(buffered, requests))
        assert await received.receive() is request
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(relay), 0.05)
        await drain.send(reply)
        assert await sent.receive() is reply
        await asyncio.wait_for(relay, 1)
        with pytest.raises(anyio.EndOfStream):
            await received.receive()
    finally:
        os.close(read)
        os.close(wake)
