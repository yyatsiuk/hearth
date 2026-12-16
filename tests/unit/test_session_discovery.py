"""Discovery holds optional declarations and preserves the last usable offline list."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest

import hearth
from hearth.mcp import server as mcp
from hearth.mcp import session_build as builds


@pytest.mark.slow
def test_worker_holds_registered_definition_missing_from_packaged_catalog(tmp_path: Path) -> None:
    package = tmp_path / "hearth"
    shutil.copytree(
        Path(hearth.__file__).parent, package, ignore=shutil.ignore_patterns("__pycache__")
    )
    catalog = package / "mcp/catalog.json"
    data = json.loads(catalog.read_bytes())
    expected = data["optional"].pop("offers")
    catalog.write_text(json.dumps(data), encoding="utf-8")

    # The registered provider records whether discovery had to resolve its definition.
    provider = package / "offers/tool.py"
    signature = "def definition() -> Tool:"
    original = provider.read_text(encoding="utf-8")
    assert signature in original
    provider.write_text(
        original.replace(
            signature,
            signature
            + """
    from pathlib import Path
    from threading import current_thread, main_thread
    Path("provider-thread").write_text("main" if current_thread() is main_thread() else "worker")
""",
        ),
        encoding="utf-8",
    )
    # No request or list runs before the provider moves out of the installation.
    script = """
import asyncio
from pathlib import Path
from hearth.mcp import server

server.hold_catalog()
assert server.session_build.start().result(timeout=10) == "whole"
marker = Path("provider-thread")
held = marker.read_text() if marker.exists() else "unresolved"
assert held == "worker", f"offer definition at end of load: {held}"
provider = Path("hearth/offers/tool.py")
provider.rename(provider.with_suffix(".removed"))
marker.unlink()
listing = asyncio.run(server.server.list_tools())
assert not marker.exists(), "offline list called the moved offer definition provider"
offers = next(tool for tool in listing if tool.name == "offers")
print(offers.model_dump_json(by_alias=True, exclude_none=True))
"""
    result = subprocess.run(
        [sys.executable, "-P", "-c", script],
        env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> mcp._Server:
    monkeypatch.setattr(mcp, "session_build", builds.SessionBuild())
    return mcp._Server("discovery-test")


@pytest.mark.parametrize("socket_exists", [False, True], ids=["offline", "socket"])
async def test_unchanged_install_with_missing_daemon_transport(
    session: mcp._Server, monkeypatch: pytest.MonkeyPatch, socket_exists: bool
) -> None:
    monkeypatch.setattr(builds, "build_id", lambda: builds.LOADED_BUILD)
    monkeypatch.setitem(sys.modules, "hearth.daemon.client", None)
    assert await asyncio.wrap_future(mcp.session_build.start()) == "not loaded"
    if socket_exists:
        socket = mcp.paths().socket
        socket.parent.mkdir(parents=True, exist_ok=True)
        socket.touch()
        with pytest.raises(ImportError, match=r"hearth\.daemon\.client"):
            await session.list_tools()
    else:
        tools = await session.list_tools()
        assert "offers" in {tool.name for tool in tools}
        assert len(tools) == 16


async def test_update_during_full_load_preserves_the_first_tool_list(
    session: mcp._Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    load = builds._load_client

    def pause_before_finishing() -> None:
        load()
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=10)

    changed = Event()
    monkeypatch.setattr(builds, "_load_client", pause_before_finishing)
    monkeypatch.setattr(
        builds, "build_id", lambda: "updated" if changed.is_set() else builds.LOADED_BUILD
    )
    pending = asyncio.wrap_future(mcp.session_build.start())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        before = await asyncio.wait_for(session.list_tools(), 5)
        assert len(before) == 16 and "offers" in {tool.name for tool in before}
        changed.set()
    finally:
        release.set()
        state = await asyncio.wait_for(pending, 10)
    assert state == "outdated"
    assert await session.list_tools() == before
