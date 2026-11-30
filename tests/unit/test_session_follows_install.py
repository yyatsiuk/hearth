"""One stdio process keeps serving through a real install edit and daemon replacement."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

import hearth
from hearth.daemon.lifecycle import probe_health, stop_daemon


async def _list(session: ClientSession, **args: bool) -> list[str]:
    result = await session.call_tool("library_list", args)
    assert not result.is_error, result
    return [part.text for part in result.content if part.type == "text"]


async def _pid(env: dict[str, str], *, start: bool = False) -> str:
    check = "ensure_running" if start else "probe_health"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"import asyncio; from hearth.daemon.lifecycle import {check}; "
        f"print(asyncio.run({check}()).pid)",
        env=env,
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await asyncio.wait_for(process.communicate(), 10)
    assert process.returncode == 0
    return out.decode().strip()


async def test_the_next_reply_and_tool_list_use_the_installed_daemon(tmp_path: Path) -> None:
    install = tmp_path / "installed"
    source = Path(hearth.__file__).parent
    shutil.copytree(source, install / "hearth", ignore=shutil.ignore_patterns("__pycache__"))
    env = {
        **os.environ,
        "PYTHONPATH": str(install),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HEARTH_MCP__TOOLS": "all",  # library_list is outside the default set
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp_server"], cwd=tmp_path, env=env
    )
    try:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert len(tools) == 15
            initial = await _list(session)
            assert len(initial) == 1 and "Library" in initial[0]
            first_pid = await _pid(env, start=True)

            renderer = install / "hearth/library/__init__.py"
            code = renderer.read_text()
            marker = 'f"Library {library}:'
            assert marker in code
            renderer.write_text(code.replace(marker, 'f"Updated library {library}:', 1))

            assert await _list(session) == [initial[0].replace("Library ", "Updated library ", 1)]
            second_pid = await _pid(env)
            assert second_pid != first_pid

            handlers = install / "hearth/daemon/library_tools.py"
            code = handlers.read_text()
            old = "async def library_list() -> Reply:"
            new = """async def library_list(details: bool = False) -> Reply:
    if details:
        return Reply(text="Rendered by the updated daemon")
"""
            assert old in code
            handlers.write_text(code.replace(old, new))

            # Use the added option even before the host chooses to refresh its catalog.
            updated = await _list(session, details=True)
            assert updated[0] == "Rendered by the updated daemon"
            assert len(updated) == 2 and "library_list" in updated[1]
            assert await _list(session, details=True) == updated[:1]
            assert await _pid(env) != second_pid
            fresh = next(t for t in (await session.list_tools()).tools if t.name == "library_list")
            assert "details" in fresh.input_schema["properties"]
    finally:
        stop = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import asyncio; from hearth.daemon.lifecycle import stop_daemon; "
            "asyncio.run(stop_daemon())",
            env=env,
        )
        assert await asyncio.wait_for(stop.wait(), 30) == 0


@pytest.mark.parametrize("broken_at_start", [False, True])
async def test_catalog_and_recovery_when_daemon_is_unavailable(
    tmp_path: Path, broken_at_start: bool
) -> None:
    config = Path(os.environ["HEARTH_HOME"]) / "config.toml"
    bad_config = "[output]\ndefault_max_chars = 'not an integer'\n"
    if broken_at_start:
        config.write_text(bad_config)
    # library_list is outside the default set. A config broken at start lists every tool.
    env = {**os.environ, "HEARTH_MCP__TOOLS": "all"}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp_server"], cwd=tmp_path, env=env
    )
    try:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            before = (await session.list_tools()).tools
            assert len(before) == 15
            assert await probe_health() is None
            old = next(tool for tool in before if tool.name == "scrape")

            config.write_text(bad_config)
            failure = await _list(session)
            assert len(failure) == 1
            assert failure[0].startswith("Hearth could not complete this request:")
            assert await probe_health() is None

            config.write_text("[output]\ndefault_max_chars = 18000\n")
            updated = await _list(session)
            assert "Library" in updated[0]
            assert len(updated) == 2 and "updated Hearth tools: scrape" in updated[1]
            assert await _list(session) == updated[:1]

            current = next(t for t in (await session.list_tools()).tools if t.name == "scrape")
            prop = "max_chars"
            assert old.input_schema["properties"][prop]["default"] == 30000
            assert current.input_schema["properties"][prop]["default"] == 18000
    finally:
        await stop_daemon()
