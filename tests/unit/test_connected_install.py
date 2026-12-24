import asyncio
import json
import shlex
import shutil
import socket
import struct
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import pytest

from hearth.config.daemon_paths import DaemonPaths, paths
from hearth.connected_browser import install as staging
from hearth.connected_browser import lease, native
from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.native import read_frame
from tests.support.platform import (
    fcntl,
    needs_connected_browser,
    needs_fcntl,
    needs_symlinks,
    unix_sockets,
)


@unix_sockets
def test_stage_directory_matches_the_pre_update_install() -> None:
    layout = DaemonPaths(home=Path("/hearth-fixture"), install_id="12345678")
    assert staging.stage_path(layout) == layout.home / "browser/a2501fce4963"


@needs_connected_browser
def test_install_upgrades_owned_launcher_and_removes_partial_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    extension = install(layout, chrome)
    launcher = extension.parent / "native-host"
    previous = launcher.read_text(encoding="utf-8")
    assert " -P -m hearth.connected_browser.native " in previous
    command = shlex.split(previous.splitlines()[-1])
    assert command[command.index("--socket") + 1] == str(layout.socket)
    monkeypatch.setattr("hearth.connected_browser.install.sys.executable", "/synthetic/python")
    assert install(layout, chrome) == extension
    assert launcher.read_text(
        encoding="utf-8"
    ) != previous and "/synthetic/python" in launcher.read_text(encoding="utf-8")
    (extension / "background.js").unlink()  # A partial stage remains removable.
    uninstall(layout)
    assert not launcher.exists()
    assert not list((chrome / "NativeMessagingHosts").iterdir())


async def test_native_frame_refuses_large_body_before_reading_it() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("=I", 64 * 1024 * 1024))
    with pytest.raises(ValueError, match="size"):
        await read_frame(reader)


@needs_symlinks
@needs_connected_browser
def test_install_refuses_symlink_and_modified_owned_asset(tmp_path: Path) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(chrome, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        install(layout, link)
    extension = install(layout, chrome)
    changed = extension / "background.js"
    changed.write_text("User modification, preserve it.", encoding="utf-8")
    with pytest.raises(ValueError, match="modified"):
        install(layout, chrome)
    with pytest.raises(ValueError, match="modified"):
        uninstall(layout)
    assert changed.read_text(encoding="utf-8") == "User modification, preserve it."


@pytest.mark.parametrize(
    ("platform", "stable", "second"),
    [
        (
            "darwin",
            "Library/Application Support/Google/Chrome",
            "Library/Application Support/Chromium",
        ),
        ("linux", ".config/google-chrome", ".config/chromium"),
    ],
)
@needs_connected_browser
def test_install_takes_ordinary_chrome_and_asks_between_two_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, stable: str, second: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CHROME_CONFIG_HOME", raising=False)
    monkeypatch.setattr("hearth.connected_browser.install.sys.platform", platform)
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    with pytest.raises(ValueError, match="--chrome-user-data-dir"):
        install(layout)
    first, other = tmp_path / stable, tmp_path / second
    beta = first.with_name({"darwin": "Chrome Beta", "linux": "google-chrome-beta"}[platform])
    for root in (beta, other):
        root.mkdir(parents=True, mode=0o700)
    with pytest.raises(ValueError, match="--chrome-user-data-dir") as error:
        install(layout)
    assert str(beta) in str(error.value) and str(other) in str(error.value)
    assert not list(tmp_path.rglob("NativeMessagingHosts"))
    first.mkdir(mode=0o700)
    extension = install(layout)
    assert list((first / "NativeMessagingHosts").glob("*.json"))
    assert not (beta / "NativeMessagingHosts").exists()
    assert install(layout) == extension  # Update the same recorded browser.
    assert not (other / "NativeMessagingHosts").exists()


@needs_connected_browser
def test_only_a_complete_changed_stage_publishes_a_new_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    extension = install(layout, chrome)
    marker = extension.parent / "build"
    first = marker.read_text(encoding="utf-8")
    assert json.loads((extension / "manifest.json").read_bytes())["version_name"] == first
    assert first in (extension / "background.js").read_text(encoding="utf-8")
    install(layout)
    assert marker.read_text(encoding="utf-8") == first

    source = tmp_path / "package-assets"
    shutil.copytree(staging.EXTENSION_ASSETS, source)
    (source / "popup.html").write_text("<title>Second build</title>", encoding="utf-8")
    monkeypatch.setattr(staging, "EXTENSION_ASSETS", source)
    write = staging._write

    def interrupted(path: Path, body: bytes, mode: int = 0o600) -> None:
        if path.name == "native-host":
            raise OSError("fixture interrupted stage")
        write(path, body, mode)

    with monkeypatch.context() as patch:
        patch.setattr(staging, "_write", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            install(layout)
    assert not marker.exists()
    install(layout)
    assert marker.read_text(encoding="utf-8") != first and marker.read_text(encoding="utf-8") in (
        extension / "background.js"
    ).read_text(encoding="utf-8")


@needs_connected_browser
def test_retiring_an_asset_checks_ownership_and_survives_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "package"
    shutil.copytree(staging.EXTENSION_ASSETS, source)
    (source / "worker.js").write_bytes(b"// old entry point")
    monkeypatch.setattr(staging, "EXTENSION_ASSETS", source)
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    profile = tmp_path / "chrome"
    profile.mkdir(mode=0o700)
    extension = install(layout, profile)
    old = extension / "worker.js"
    other = extension / "owner.txt"
    other.write_text("keep", encoding="utf-8")
    (source / old.name).unlink()
    old.write_text("modified locally", encoding="utf-8")
    with pytest.raises(ValueError, match="modified"):
        install(layout)
    assert old.read_text(encoding="utf-8") == "modified locally"

    old.write_bytes(b"// old entry point")
    write = staging._write

    def interrupted(path: Path, body: bytes, mode: int = 0o600) -> None:
        if path.name == "build":
            raise OSError("fixture stopped before publish")
        write(path, body, mode)

    with monkeypatch.context() as patch:
        patch.setattr(staging, "_write", interrupted)
        with pytest.raises(OSError, match="before publish"):
            install(layout)
    assert not old.exists() and not (extension.parent / "build").exists()
    assert str(old) in json.loads((extension.parent / "installation.json").read_bytes())
    install(layout)
    assert str(old) not in json.loads((extension.parent / "installation.json").read_bytes())
    assert other.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("managed", [True, False], ids=["staged", "explicit"])
def test_staged_native_launcher_follows_the_home_socket(managed) -> None:
    layout = paths()
    staged = layout.install_socket if managed else layout.home / "explicit.sock"
    assert native._listener_address(staged) == (layout.socket if managed else staged)


@asynccontextmanager
async def _native_host(address, greeting):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        "-m",
        "hearth.connected_browser.native",
        "--socket",
        str(address),
        f"chrome-extension://{native.EXTENSION_ID}/",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        body = json.dumps(greeting).encode()
        process.stdin.write(struct.pack("=I", len(body)) + body)
        await process.stdin.drain()
        async with asyncio.timeout(5):
            yield process.stdout
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 5)


async def _ended_session(reader, writer):
    try:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 410 Gone\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


@unix_sockets
@pytest.mark.slow
@pytest.mark.parametrize("launcher", ["install_socket", "socket"])
async def test_native_host_reaches_the_daemon_before_and_after_upgrade(launcher) -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    greeting = {"type": "hello", "version": 1, "connected": True, "resume": "0" * 32}
    staged = getattr(layout, launcher)

    async with _native_host(staged, greeting) as output:
        # A manual connection reports a missing daemon immediately.
        assert await output.read() == b""
    async with (
        await asyncio.start_unix_server(_ended_session, path=layout.install_socket),
        _native_host(staged, greeting) as output,
    ):
        assert json.loads(await read_frame(output))["reason"] == "ended"
    # Leave the old address present but refusing. Only the new daemon can answer.
    with socket.socket(socket.AF_UNIX) as stale:
        layout.install_socket.unlink(missing_ok=True)
        stale.bind(str(layout.install_socket))
    async with (
        await asyncio.start_unix_server(_ended_session, path=layout.socket),
        _native_host(staged, greeting) as output,
    ):
        assert json.loads(await read_frame(output))["reason"] == "ended"


@unix_sockets
@pytest.mark.slow
async def test_startup_probe_finds_legacy_listener_after_host_starts() -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    async with _native_host(layout.socket, {"type": "startup", "profile": True}) as output:
        assert json.loads(await read_frame(output))["type"] == "startup_waiting"
        with socket.socket(socket.AF_UNIX) as old:
            old.bind(str(layout.install_socket))
            old.listen()
            assert json.loads(await read_frame(output))["type"] == "startup_ready"


@unix_sockets
@needs_fcntl
async def test_native_probe_waits_while_modern_owner_drains() -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    with (
        layout.lock.with_suffix(".owner").open("w", encoding="utf-8") as owner,
        socket.socket(socket.AF_UNIX) as old,
    ):
        fcntl.flock(owner, fcntl.LOCK_EX)
        old.bind(str(layout.install_socket))
        old.listen()
        async with _native_host(layout.socket, {"type": "startup", "profile": True}) as output:
            assert json.loads(await read_frame(output))["type"] == "startup_waiting"


@unix_sockets
@needs_symlinks
@pytest.mark.slow
async def test_waiting_keepalive_finds_shared_daemon_after_stale_install_socket(
    monkeypatch,
) -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    with socket.socket(socket.AF_UNIX) as stale:
        stale.bind(str(layout.install_socket))
    # A different installation publishes its shared address after the first refusal.
    other = layout.model_copy(update={"install_id": "11111111"}).install_socket
    post = native.httpx.AsyncClient.post

    async def post_then_publish(client, *args, **kwargs):
        try:
            return await post(client, *args, **kwargs)
        except native.httpx.ConnectError:
            if not layout.socket.exists():
                layout.socket.symlink_to(other)
            raise

    monkeypatch.setattr(native.httpx.AsyncClient, "post", post_then_publish)
    async with (
        await asyncio.start_unix_server(_ended_session, path=other),
        AsyncExitStack() as clients,
        asyncio.timeout(3),
    ):
        connection = await native._connect(
            asyncio.StreamReader(),
            layout.install_socket,
            "/v1/browser/keepalive",
            b"{}",
            {},
            clients,
        )
        assert connection is not None and connection[1].status_code == 410


def test_explicit_browser_pause_follows_the_home_across_installations(monkeypatch) -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    previous = layout.model_copy(update={"install_id": "1234abcd"}).install_lock
    previous.with_suffix(".browser-paused").touch()
    assert lease.cli_paused()
    lease.set_cli_pause(False)
    assert not lease.cli_paused()
    lease.set_cli_pause(True)
    monkeypatch.setattr(
        lease, "paths", lambda: layout.model_copy(update={"install_id": "abababab"})
    )
    assert lease.cli_paused()
