"""One stdio process keeps serving through a real install edit and daemon replacement."""

import asyncio
import json
import os
import shutil
import sys
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path

import psutil
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

import hearth
from hearth.config.daemon_paths import paths
from hearth.daemon.lifecycle import SessionOutdated, probe_health, stop_daemon
from tests.support.platform import WINDOWS
from tests.support.session_stdio import StdioSession, stdio_server

pytestmark = pytest.mark.slow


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


@pytest.fixture
async def installed(tmp_path: Path) -> AsyncIterator[tuple[Path, dict[str, str]]]:
    install = tmp_path / "installed"
    source = Path(hearth.__file__).parent
    shutil.copytree(source, install / "hearth", ignore=shutil.ignore_patterns("__pycache__"))
    env = {
        **os.environ,
        "PYTHONPATH": str(install),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HEARTH_MCP__TOOLS": "all",  # library_list is outside the default set
    }
    try:
        yield install, env
    finally:
        stop = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import asyncio, psutil\n"
            "from hearth.daemon.lifecycle import probe_health, stop_daemon\n"
            "health = asyncio.run(probe_health())\n"
            "daemon = psutil.Process(health.pid) if health else None\n"
            "asyncio.run(stop_daemon())\n"
            "if daemon: daemon.wait(10)",
            env=env,
        )
        assert await asyncio.wait_for(stop.wait(), 30) == 0


async def test_the_next_reply_and_tool_list_use_the_installed_daemon(
    tmp_path: Path, installed: tuple[Path, dict[str, str]]
) -> None:
    install, env = installed
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=tmp_path, env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert len(tools) == 17
        initial = await _list(session)
        assert len(initial) == 1 and "Library" in initial[0]
        first_pid = await _pid(env, start=True)

        renderer = install / "hearth/library/__init__.py"
        code = renderer.read_text(encoding="utf-8")
        marker = 'f"Library {library}:'
        assert marker in code
        renderer.write_text(
            code.replace(marker, 'f"Updated library {library}:', 1), encoding="utf-8"
        )

        assert await _list(session) == [initial[0].replace("Library ", "Updated library ", 1)]
        second_pid = await _pid(env)
        assert second_pid != first_pid

        handlers = install / "hearth/daemon/library_tools.py"
        code = handlers.read_text(encoding="utf-8")
        old = "async def library_list() -> Reply:"
        new = """async def library_list(details: bool = False) -> Reply:
    if details:
        return Reply(text="Rendered by the updated daemon")
"""
        assert old in code
        handlers.write_text(code.replace(old, new), encoding="utf-8")

        # Use the added option even before the host chooses to refresh its catalog.
        updated = await _list(session, details=True)
        assert updated[0] == "Rendered by the updated daemon"
        assert len(updated) == 2 and "library_list" in updated[1]
        assert await _list(session, details=True) == updated[:1]
        assert await _pid(env) != second_pid
        fresh = next(t for t in (await session.list_tools()).tools if t.name == "library_list")
        assert "details" in fresh.input_schema["properties"]


@pytest.mark.parametrize("broken_at_start", [False, True])
async def test_catalog_and_recovery_when_daemon_is_unavailable(
    tmp_path: Path, broken_at_start: bool
) -> None:
    config = Path(os.environ["HEARTH_HOME"]) / "config.toml"
    bad_config = "[output]\ndefault_max_chars = 'not an integer'\n"
    if broken_at_start:
        config.write_text(bad_config, encoding="utf-8")
    # library_list is outside the default set. A config broken at start lists every tool.
    env = {**os.environ, "HEARTH_MCP__TOOLS": "all"}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=tmp_path, env=env
    )
    try:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            before = (await session.list_tools()).tools
            assert len(before) == 17
            assert await probe_health() is None
            old = next(tool for tool in before if tool.name == "scrape")

            config.write_text(bad_config, encoding="utf-8")
            failure = await _list(session)
            assert len(failure) == 1
            assert failure[0].startswith("Hearth could not complete this request:")
            assert await probe_health() is None

            config.write_text("[output]\ndefault_max_chars = 18000\n", encoding="utf-8")
            updated = await _list(session)
            assert "Library" in updated[0]
            assert len(updated) == 2 and "updated Hearth tools: scrape" in updated[1]
            assert await _list(session) == updated[:1]

            current = next(t for t in (await session.list_tools()).tools if t.name == "scrape")
            prop = "max_chars"
            assert old.input_schema["properties"][prop]["default"] == 30000
            assert current.input_schema["properties"][prop]["default"] == 18000
    finally:
        # The run's process guard reports a daemon that is still exiting.
        health = await probe_health()
        with suppress(psutil.NoSuchProcess):
            daemon = psutil.Process(health.pid) if health else None
            await stop_daemon()
            if daemon is not None:
                await asyncio.to_thread(daemon.wait, 10)


def _replace(path: Path, old: str, new: str) -> None:
    source = path.read_text(encoding="utf-8")
    assert old in source
    path.write_text(source.replace(old, new), encoding="utf-8")


def _refactor(install: Path) -> None:
    package = install / "hearth"
    renames = {
        "hearth.daemon.batch_recovery": "hearth.daemon.batch_reader",
        "hearth.tools.errors": "hearth.tools.failures",
    }
    for old, new in renames.items():
        (install / old.replace(".", "/")).with_suffix(".py").rename(
            (install / new.replace(".", "/")).with_suffix(".py")
        )
    for path in package.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        rewritten = source
        for old, new in renames.items():
            rewritten = rewritten.replace(old, new)
        if rewritten != source:
            path.write_text(rewritten, encoding="utf-8")
    _replace(package / "library/__init__.py", 'f"Library {library}:', 'f"Updated {library}:')


@pytest.mark.parametrize("missing_catalog", [False, True], ids=["intact", "missing-catalog"])
async def test_whole_session_survives_a_client_refactor(
    tmp_path: Path, installed: tuple[Path, dict[str, str]], missing_catalog: bool
) -> None:
    install, env = installed
    config = Path(env["HEARTH_HOME"]) / "config.toml"
    config.write_text('[[policy]]\nhost = "example-forum.com"\ndeny = true\n', encoding="utf-8")
    catalog = install / "hearth/mcp/catalog.json"
    saved = tmp_path / "saved-catalog.json"
    if missing_catalog:
        catalog.rename(saved)
    async with stdio_server(env, tmp_path) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        first = await session.request("tools/call", name="library_list", arguments={})
        original = first["content"][0]["text"]
        assert original.startswith("Library ")

        # The first call waited for this build's worker while its catalog was missing.
        # Restore the data for the updated daemon before moving the old client's modules.
        if missing_catalog:
            saved.rename(catalog)
        _refactor(install)
        updated = await session.request("tools/call", name="library_list", arguments={})
        assert updated["content"][0]["text"] == original.replace("Library ", "Updated ", 1)
        batch = await session.request(
            "tools/call",
            name="batch_scrape",
            arguments={"urls": ["https://example-forum.com/"], "fallback": False},
        )
        config.write_text("[output]\ndefault_max_chars = 'not an integer'\n", encoding="utf-8")
        failure = await session.request("tools/call", name="library_list", arguments={})
        assert "Denied by host policy" in batch["content"][0]["text"], batch
        assert failure["content"][0]["text"] == (
            f"Hearth could not complete this request: {SessionOutdated()}"
        )


@pytest.mark.parametrize("offers_installed", [False, True], ids=["removed", "installed"])
async def test_update_between_initialize_and_initialized(
    tmp_path: Path, installed: tuple[Path, dict[str, str]], offers_installed: bool
) -> None:
    install, env = installed
    config = Path(env["HEARTH_HOME"]) / "config.toml"
    config.write_text("[output]\ndefault_max_chars = 17321\n", encoding="utf-8")
    async with stdio_server(env, tmp_path) as session:
        await session.initialize()
        _refactor(install)
        # The updated reader understands a new field that the old reader rejects.
        catalog_file = install / "hearth/mcp/catalog.json"
        data = json.loads(catalog_file.read_bytes())
        data["edition"] = "new"
        catalog_file.write_text(json.dumps(data), encoding="utf-8")
        _replace(
            install / "hearth/mcp/packaged_catalog.py",
            "class Declarations(Frozen):",
            'class Declarations(Frozen):\n    edition: str = "old"',
        )
        # The worker only starts after the notification, so its registrations are deterministic.
        if not offers_installed:
            (install / "hearth/offers").rename(install / "removed-offers")
        await session.send("notifications/initialized")
        listing = await session.request("tools/list")
        optional = list(data["optional"].values()) if offers_installed else []
        expected_tools = optional + data["builtins"]
        assert [tool["name"] for tool in listing["tools"]] == [t["name"] for t in expected_tools]
        scrape = next(t for t in expected_tools if t["name"] == "scrape")
        scrape["inputSchema"]["properties"]["max_chars"]["default"] = 17321
        assert listing["tools"] == expected_tools
        assert "No module named" not in json.dumps(listing)
        # Pipeline the requests before the first reply retires this stdio process. On Windows
        # it stays until the agent closes it, and each reply says to reconnect.
        names = sorted({tool["name"] for tool in data["builtins"]} | set(data["optional"]))
        ids = set(range(100, 100 + len(names)))
        for request_id, name in enumerate(names, 100):
            await session.send("tools/call", id=request_id, params={"name": name, "arguments": {}})
        messages = set()
        for _ in names:
            frame = await session.receive()
            ids.remove(frame["id"])
            (part,) = frame["result"]["content"]
            messages.add(part["text"])
        assert not ids and len(messages) == 1
        outcome = "could not follow the update" if WINDOWS else "this server is stopping"
        assert outcome in messages.pop()
        assert not paths().socket.exists(), "an outdated session started a daemon"


# Add a test-only frame after the production initialized handler and its background work.
# This lets the driver edit the files after loading without making a tool call or sleeping.
_AFTER_LOADING = """
from hearth.mcp import server as module

async def after_loading(ctx, call_next):
    result = await call_next(ctx)
    if ctx.method == "notifications/initialized":
        build = getattr(module, "session_build", None)
        if build is not None:
            assert build._future is not None
            build._future.result(timeout=15)
        await ctx.session.send_tool_list_changed()
    return result

module.server.middleware.insert(0, after_loading)
module.main()
"""


async def test_first_offline_list_after_catalog_repair_includes_offers(
    tmp_path: Path, installed: tuple[Path, dict[str, str]]
) -> None:
    install, env = installed
    catalog = install / "hearth/mcp/catalog.json"
    saved = catalog.rename(tmp_path / "saved-catalog.json")
    async with stdio_server(env, tmp_path, launcher=_AFTER_LOADING) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        assert (await session.receive())["method"] == "notifications/tools/list_changed"
        saved.rename(catalog)
        listing = await session.request("tools/list")
        assert "offers" in [tool["name"] for tool in listing["tools"]]


def _runs_in(session: StdioSession, pid: int) -> bool:
    # `python.exe` of a Windows virtual environment is a launcher: the session we started is
    # its child, and that child asks the verifier.
    return session.pid == (psutil.Process(pid).ppid() if WINDOWS else pid)


async def test_first_call_after_daemon_edit_uses_the_installed_verifier(
    tmp_path: Path, installed: tuple[Path, dict[str, str]]
) -> None:
    install, env = installed
    async with stdio_server(env, tmp_path, launcher=_AFTER_LOADING) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        assert (await session.receive())["method"] == "notifications/tools/list_changed"

        verifier_parent = tmp_path / "verifier-parent"
        _replace(
            install / "hearth/daemon/verify.py",
            "def main() -> int:",
            "def main() -> int:\n    import os\n    from pathlib import Path\n"
            f"    Path({str(verifier_parent)!r}).write_text(str(os.getppid()))",
        )
        config = Path(env["HEARTH_HOME"]) / "config.toml"
        config.write_text("[output]\ndefault_max_chars = 'not an integer'\n", encoding="utf-8")
        failure = await session.request("tools/call", name="library_list", arguments={})
        assert verifier_parent.exists(), "first tool call did not ask the installed verifier"
        assert _runs_in(session, int(verifier_parent.read_text(encoding="utf-8")))
        assert failure["content"][0]["text"] == (
            f"Hearth could not complete this request: {SessionOutdated()}"
        )

        verifier_parent.unlink()
        config.write_text("", encoding="utf-8")
        repaired = await session.request("tools/call", name="library_list", arguments={})
        assert repaired["content"][0]["text"].startswith("Library ")
        assert _runs_in(session, int(verifier_parent.read_text(encoding="utf-8")))
