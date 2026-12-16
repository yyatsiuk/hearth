"""Drive a real stdio connection across the policy.py -> policy/host_pause.py move."""

import asyncio
import os
import shutil
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from anyio.abc import Process
from mcp.client import stdio
from mcp.client.session import ClientSession

import hearth
from hearth.daemon import build
from hearth.tools.error_text import SESSION_OUTDATED, incomplete_request
from tests.support.platform import WINDOWS

pytestmark = pytest.mark.slow

# Only replace the daemon wire. A batch still imports and runs its actual stream reader.
_LAUNCH = """
import asyncio, json
from pathlib import Path
import httpx
import hearth.policy
from hearth.daemon.build import LOADED_BUILD
from hearth.daemon.client import ServiceClient
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.cli import app

async def wire(self, method, endpoint, body, headers, **kwargs):
    assert method == "POST"
    if endpoint.endswith("/batch_scrape"):
        assert headers["Accept"] == BATCH_REPLY_MEDIA
        lines = [{"urls": body.arguments["urls"], "max_chars_each": 100}, {"text": "Batch read"}]
        data = "".join(json.dumps(line) + "\\n" for line in lines).encode()
        return httpx.Response(200, headers={"Content-Type": BATCH_REPLY_MEDIA}, content=data)
    if endpoint.endswith("/library_search"):
        query = body.arguments["query"]
        if query == "missing":
            raise ImportError("unavailable after update")
        Path(query).touch()
        while not Path("release").exists():
            await asyncio.sleep(0.01)
        if query == "late-import":
            from hearth.policy.host_pause import recovery_evidence
        return httpx.Response(200, json={"text": "X" * 262144})
    assert endpoint.endswith("/library_list")
    return httpx.Response(200, json={"text": LOADED_BUILD})
ServiceClient._request_with_retry = wire
app(args=["mcp", "--tools", "all"])
"""
_SOURCE = Path(hearth.__file__).parent
_BATCH = {"urls": ["https://example.org/"], "fallback": False}


async def _entered(marker: Path) -> None:
    async with asyncio.timeout(5):
        while not await asyncio.to_thread(marker.exists):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.01)


def _copy(package: Path) -> None:
    shutil.copytree(_SOURCE, package, ignore=shutil.ignore_patterns("__pycache__"))


def _old_install(package: Path, *, whole: bool) -> None:
    _copy(package)
    policy = (package / "policy").rename(package.parent / "saved-policy")
    (policy / "__init__.py").rename(package / "policy.py")
    (policy / "host_pause.py").rename(package / "host_pause.py")
    status = package / "output/document/status.py"
    source = status.read_text(encoding="utf-8")
    status.write_text(
        source.replace("hearth.policy.host_pause", "hearth.host_pause"), encoding="utf-8"
    )
    if not whole:
        # The first preload import fails before batch_recovery, but single calls work.
        (package / "answers/data/reply.py").unlink()


@asynccontextmanager
async def _connection(
    folder: Path, sdk_setup: str = ""
) -> AsyncIterator[tuple[ClientSession, Process]]:
    params = stdio.StdioServerParameters(
        command=sys.executable,
        args=["-P", "-c", sdk_setup + _LAUNCH],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(folder / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    spawn = stdio._create_platform_compatible_process
    children: list[Process] = []

    async def record(**kwargs: Any) -> Process:
        child = await spawn(**kwargs)
        children.append(child)
        return child

    with (
        (folder / "stderr").open("a", encoding="utf-8") as errors,
        patch.object(stdio, "_create_platform_compatible_process", record),
    ):
        async with (
            stdio.stdio_client(params, errlog=errors) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            yield session, children[0]


@pytest.mark.parametrize("whole", [False, True], ids=["incomplete", "whole"])
async def test_session_after_policy_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, whole: bool
) -> None:
    package = tmp_path / "src/hearth"
    await asyncio.to_thread(_old_install, package, whole=whole)
    test_file = tmp_path / "tests/unit/test_session_policy_move.py"
    test_file.parent.mkdir(parents=True)
    shutil.copyfile(__file__, test_file)
    monkeypatch.setattr(build, "package_directory", lambda: package)
    old = build.build_id()
    async with _connection(tmp_path) as (session, process):
        catalog = (await session.list_tools()).tools
        assert (await session.call_tool("library_list", {})).content[0].text == old
        (package / "mcp/catalog.json").touch()
        test_file.touch()
        assert build.build_id() == old
        assert (await session.call_tool("library_list", {})).content[0].text == old

        # The SDK intentionally sends no reply to a request cancelled by its caller.
        cancelled = asyncio.create_task(session.call_tool("library_search", {"query": "cancel"}))
        await _entered(tmp_path / "cancel")
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        slow = asyncio.create_task(session.call_tool("library_search", {"query": "entered"}))
        try:
            await _entered(tmp_path / "entered")
            package.rename(tmp_path / "retired")
            await asyncio.to_thread(_copy, package)
            new = build.build_id()
            assert old != new
            reply = await session.call_tool("batch_scrape", _BATCH)
            assert not reply.is_error and reply.content
            assert process.returncode is None
            if not whole:
                retry = await asyncio.wait_for(session.call_tool("library_list", {}), 3)
        finally:
            (tmp_path / "release").touch()
            result = await asyncio.wait_for(slow, 5)
        assert result.content[0].text == "X" * 262144
        if whole:
            assert reply.content[0].text == "Batch read"
            failed = await session.call_tool("library_search", {"query": "missing"})
            assert "could not follow the update" in failed.content[0].text
            assert (await session.list_tools()).tools == catalog
            assert (await session.call_tool("batch_scrape", _BATCH)).content[0].text == "Batch read"
            assert process.returncode is None
        else:
            await _check_exit(process)
            assert reply.content[0].text == retry.content[0].text == _notice(old, new)

    async with _connection(tmp_path) as (fresh, replacement):
        assert (await fresh.call_tool("library_list", {})).content[0].text == new
        assert (await fresh.call_tool("batch_scrape", _BATCH)).content[0].text == "Batch read"
        assert (await fresh.list_tools()).tools == catalog
        assert replacement.returncode is None
    assert "traceback" not in (tmp_path / "stderr").read_text(encoding="utf-8").lower()


async def _check_exit(process: Process) -> None:
    """The server ends itself while its client still holds stdin open.

    Windows cannot wake a blocked read of a pipe. There the server stays and each reply says
    to reconnect, as with an SDK without our hooks (test_public_stdio_fallback). It ends when
    the client closes stdin, like any session.
    """
    if WINDOWS:
        assert process.returncode is None
        return
    # Teardown by the client cannot make this assertion pass.
    assert await asyncio.wait_for(process.wait(), 5) == 0


def _notice(old: str, new: str) -> str:
    if WINDOWS:
        return incomplete_request(SESSION_OUTDATED)
    return (
        f"Hearth was updated after this session started (running {old}, installed {new}), "
        "so this server is stopping. Call the tool again, or if Hearth is unavailable, "
        "reconnect it (Claude Code: /mcp, choose hearth, Reconnect) or start a new session."
    )


async def test_incomplete_session_import_error_during_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "src/hearth"
    await asyncio.to_thread(_old_install, package, whole=False)
    monkeypatch.setattr(build, "package_directory", lambda: package)
    old = build.build_id()
    async with _connection(tmp_path) as (session, process):
        await session.list_tools()
        call = asyncio.create_task(session.call_tool("library_search", {"query": "late-import"}))
        try:
            await _entered(tmp_path / "late-import")
            package.rename(tmp_path / "retired")
            await asyncio.to_thread(_copy, package)
        finally:
            (tmp_path / "release").touch()
        reply = await asyncio.wait_for(call, 5)
        await _check_exit(process)
        assert not reply.is_error and reply.content[0].text == _notice(old, build.build_id())
    assert "traceback" not in (tmp_path / "stderr").read_text(encoding="utf-8").lower()


@pytest.mark.parametrize("hook", ["_claim_fd", "_open_stdin_diversion"])
@pytest.mark.parametrize("change", ["missing", "signature"])
async def test_public_stdio_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hook: str, change: str
) -> None:
    package = tmp_path / "src/hearth"
    await asyncio.to_thread(_old_install, package, whole=False)
    monkeypatch.setattr(build, "package_directory", lambda: package)
    # Model an SDK that still implements its public transport but changed its private exports.
    setup = f"""
import sys, types
import mcp.server.stdio as original
sdk = types.ModuleType(original.__name__)
vars(sdk).update(vars(original))
if {change!r} == "missing":
    delattr(sdk, {hook!r})
else:
    setattr(sdk, {hook!r}, lambda unexpected: None)
sys.modules[sdk.__name__] = sys.modules["mcp.server"].stdio = sdk
"""
    async with _connection(tmp_path, setup) as (session, process):
        assert "library_list" in [tool.name for tool in (await session.list_tools()).tools]
        reply = await session.call_tool("library_list", {})
        assert not reply.is_error and reply.content[0].text == build.build_id()
        package.rename(tmp_path / "retired")
        await asyncio.to_thread(_copy, package)
        for _ in range(2):
            reply = await session.call_tool("batch_scrape", _BATCH)
            assert "server could not follow the update. Reconnect hearth" in reply.content[0].text
        assert process.returncode is None
    assert "traceback" not in (tmp_path / "stderr").read_text(encoding="utf-8").lower()
