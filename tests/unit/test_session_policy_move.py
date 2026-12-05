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
    status.write_text(status.read_text().replace("hearth.policy.host_pause", "hearth.host_pause"))
    if not whole:
        # The first preload import fails before batch_recovery, but single calls work.
        (package / "answers/data/reply.py").unlink()


@asynccontextmanager
async def _connection(folder: Path) -> AsyncIterator[tuple[ClientSession, Process]]:
    params = stdio.StdioServerParameters(
        command=sys.executable,
        args=["-P", "-c", _LAUNCH],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(folder), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    spawn = stdio._create_platform_compatible_process
    children: list[Process] = []

    async def record(**kwargs: Any) -> Process:
        child = await spawn(**kwargs)
        children.append(child)
        return child

    with (
        (folder / "stderr").open("a") as errors,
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
    package = tmp_path / "hearth"
    await asyncio.to_thread(_old_install, package, whole=whole)
    monkeypatch.setattr(build, "package_directory", lambda: package)
    old = build.build_id()
    async with _connection(tmp_path) as (session, process):
        catalog = (await session.list_tools()).tools
        assert (await session.call_tool("library_list", {})).content[0].text == old
        (tmp_path / "README.md").touch()
        (tmp_path / "test_example.py").touch()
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
            expected = (
                f"Hearth was updated after this session started (running {old}, installed {new}) "
                "and this server is restarting. Call the tool again, or if Hearth is unavailable, "
                "reconnect it (Claude Code: /mcp, choose hearth, Reconnect) or start a new session."
            )
            assert not reply.is_error and reply.content[0].text == (
                "Batch read" if whole else expected
            )
            assert process.returncode is None
            if not whole:
                retry = await asyncio.wait_for(session.call_tool("library_list", {}), 3)
                assert retry.content[0].text == expected
        finally:
            (tmp_path / "release").touch()
            result = await asyncio.wait_for(slow, 5)
        assert result.content[0].text == "X" * 262144
        if whole:
            failed = await session.call_tool("library_search", {"query": "missing"})
            assert "could not follow the update" in failed.content[0].text
            assert (await session.list_tools()).tools == catalog
            assert (await session.call_tool("batch_scrape", _BATCH)).content[0].text == "Batch read"
            assert process.returncode is None
        else:
            # Stdin is still open: teardown by the client cannot make this assertion pass.
            assert await asyncio.wait_for(process.wait(), 5) == 0

    async with _connection(tmp_path) as (fresh, replacement):
        assert (await fresh.call_tool("library_list", {})).content[0].text == new
        assert (await fresh.call_tool("batch_scrape", _BATCH)).content[0].text == "Batch read"
        assert (await fresh.list_tools()).tools == catalog
        assert replacement.returncode is None
    assert "traceback" not in (tmp_path / "stderr").read_text().lower()
