"""A home keeps one browser owner across installs, socket loss and slow shutdown."""

import asyncio
import errno
import os
import shutil
import socket
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import psutil
import pytest
from fastapi import FastAPI

import hearth
from hearth.config import daemon_paths
from hearth.daemon import __main__ as daemon_main
from hearth.daemon import lifecycle, processes, shutdown_receipt
from hearth.daemon.sockets import socket_identity
from tests.support.platform import fcntl, needs_fcntl, needs_symlinks, unix_sockets


@needs_symlinks
def test_install_paths_and_home_aliases_find_one_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ("long-name" * 14)
    home.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(home)
    monkeypatch.setenv("HEARTH_HOME", str(home))
    first = daemon_paths.paths()
    monkeypatch.setattr(daemon_paths, "package_directory", lambda: tmp_path / "other-install")
    monkeypatch.setenv("HEARTH_HOME", str(alias))
    second = daemon_paths.paths()
    if daemon_paths.uses_loopback():  # a file is opened through either spelling
        assert first.socket.resolve() == second.socket.resolve()
    else:
        assert first.socket == second.socket
    assert first.lock.resolve() == second.lock.resolve()


@pytest.mark.parametrize("missing", [False, True], ids=["refused", "missing"])
async def test_unreachable_owner_keeps_its_slot_while_draining(monkeypatch, missing) -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir(parents=True)
    if not missing:
        layout.socket.touch()
    before = socket_identity(layout.socket)
    reached = asyncio.Event()

    async def no_listener(*args):
        reached.set()
        return None

    def forbidden(*args):
        pytest.fail("a second child was started while the previous owner held the home")

    monkeypatch.setattr(lifecycle, "probe_health", no_listener)
    monkeypatch.setattr(lifecycle, "_spawn", forbidden)
    monkeypatch.setattr(lifecycle.orphan_start, "spawn", forbidden)
    with lifecycle.sockets.claim_home():
        task = asyncio.create_task(lifecycle.ensure_running())
        try:
            await asyncio.wait_for(reached.wait(), 10)
            await asyncio.sleep(0.2)
            if task.done():
                task.result()
            assert socket_identity(layout.socket) == before
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@unix_sockets
@pytest.mark.slow
@pytest.mark.parametrize("replace", [False, True], ids=["removed", "rebound"])
async def test_listener_loss_drains_and_keeps_other_listener(monkeypatch, replace) -> None:
    layout = daemon_paths.paths()
    finished = []
    with socket.socket(socket.AF_UNIX) as other:

        class Server:
            def __init__(self, config):
                self.should_exit = False

            async def serve(self, sockets):
                await asyncio.sleep(0.1)
                assert not self.should_exit
                layout.socket.unlink()
                if replace:
                    other.bind(str(layout.socket))
                    other.listen()
                async with asyncio.timeout(3):
                    while not self.should_exit:  # noqa: ASYNC110 - Uvicorn polls this flag
                        await asyncio.sleep(0.02)

        monkeypatch.setattr(daemon_main, "create_app", lambda *args: FastAPI())
        monkeypatch.setattr(daemon_main.uvicorn, "Server", Server)
        monkeypatch.setattr(daemon_main.BrowserShutdown, "finish", lambda self: finished.append(1))
        await daemon_main.serve()
        assert finished == [1]
        assert layout.socket.exists() == replace


# Windows has one address per home. test_loopback_daemon.py checks that a daemon which ends
# removes its own address only.
@unix_sockets
@pytest.mark.parametrize("invalid", ["symlink-loop", "non-directory"])
def test_unresolvable_shared_address_retires_only_its_own_socket(invalid) -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir()
    binding = lifecycle.sockets.bind_listener()
    try:
        layout.socket.unlink()
        target = layout.socket if invalid == "symlink-loop" else layout.lock / "missing"
        layout.lock.touch()
        layout.socket.symlink_to(target)
        assert not lifecycle.sockets.still_serving(layout.socket, binding.identity)
        lifecycle.sockets.release_listener(binding.identity)
        assert layout.socket.is_symlink()
        assert not layout.install_socket.exists()
    finally:
        binding.listener.close()


@unix_sockets
@pytest.mark.parametrize(
    "error",
    [OSError(errno.EMFILE, "too many files"), psutil.AccessDenied(), psutil.TimeoutExpired(1)],
)
async def test_uncertain_listener_probe_retries_until_confirmed_loss(monkeypatch, error) -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir()
    other = layout.model_copy(update={"install_id": "11111111"})
    other.install_lock.touch()
    ticks = []
    server = Mock(should_exit=False)
    stat = Path.stat
    shared = layout.socket

    def probe_stat(path, *args, **kwargs):
        if path == shared and not ticks and isinstance(error, OSError):
            raise error
        return stat(path, *args, **kwargs)

    def homes(home):
        if not ticks and isinstance(error, psutil.Error):
            raise error
        return ()

    async def tick(delay):
        assert not server.should_exit
        ticks.append(delay)
        if len(ticks) == 2:
            layout.socket.unlink()
        assert len(ticks) <= 2

    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(layout.socket))
        identity = socket_identity(layout.socket)
        assert identity
        monkeypatch.setattr(Path, "stat", probe_stat)
        monkeypatch.setattr(processes, "marked_daemon_homes", homes)
        monkeypatch.setattr(daemon_main.asyncio, "sleep", tick)
        await daemon_main._watch_listener(daemon_main.Binding(listener, identity), server)
    assert len(ticks) == 2
    assert server.should_exit


@unix_sockets
async def test_pre_update_launcher_cannot_serve_without_home_ownership(monkeypatch) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        monkeypatch.setattr(
            daemon_main, "inherited_listener", lambda: daemon_main.Binding(listener, (3, 7))
        )
        with pytest.raises(RuntimeError, match="Package changed"):
            await daemon_main.serve()


@needs_fcntl
@pytest.mark.slow
async def test_concurrent_installs_share_one_daemon(tmp_path: Path) -> None:
    source = Path(hearth.__file__).parent
    copy = tmp_path / "second"
    shutil.copytree(source, copy / "hearth", ignore=shutil.ignore_patterns("__pycache__"))

    async def client(install: Path, action: str) -> bytes:
        script = """
import asyncio
import sys
import psutil
from hearth.daemon.lifecycle import ensure_running, probe_health, stop_daemon

if sys.argv[1] == "start":
    print(asyncio.run(ensure_running()).pid)
else:
    health = asyncio.run(probe_health())
    if health:
        daemon = psutil.Process(health.pid)
        asyncio.run(stop_daemon())
        daemon.wait(5)
"""
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-P",
            "-c",
            script,
            action,
            env={**os.environ, "PYTHONPATH": str(install)},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), 20)
        assert proc.returncode == 0, err.decode()
        return out.strip()

    foreign = daemon_paths.paths().install_lock.with_name("hearthd-12345678.lock")
    foreign.parent.mkdir(parents=True)
    foreign.touch()
    try:
        first, second = await asyncio.gather(client(source.parent, "start"), client(copy, "start"))
        assert first == second
        with foreign.open("rb") as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        await client(source.parent, "stop")
        await client(copy, "stop")


@unix_sockets
async def test_startup_does_not_credit_a_different_pid(monkeypatch) -> None:
    process = Mock(pid=40)
    health = lifecycle.Health(version=hearth.__version__, build_id="installed", pid=41)
    monkeypatch.setattr(lifecycle, "probe_health", AsyncMock(return_value=health))
    cleanup = AsyncMock()
    monkeypatch.setattr(lifecycle, "_cleanup_failed_start", cleanup)
    with socket.socket(socket.AF_UNIX) as listener:
        binding = daemon_main.Binding(listener, (1, 2))
        with pytest.raises(lifecycle.DaemonUnavailable):
            await lifecycle._await_started(process, "installed", binding)
        cleanup.assert_awaited_once_with(process, binding)


@unix_sockets
async def test_a_start_on_a_busy_machine_is_waited_for(monkeypatch) -> None:
    clock = iter(range(0, 60, 5))
    now = [0]

    async def health_after_30_s() -> lifecycle.Health | None:
        now[0] = next(clock)
        ready = lifecycle.Health(version=hearth.__version__, build_id="installed", pid=40)
        return ready if now[0] >= 30 else None

    monkeypatch.setattr(lifecycle, "time", Mock(monotonic=lambda: now[0]))
    monkeypatch.setattr(lifecycle, "probe_health", health_after_30_s)
    cleanup = AsyncMock()
    monkeypatch.setattr(lifecycle, "_cleanup_failed_start", cleanup)
    process = Mock(pid=40, poll=Mock(return_value=None))
    with socket.socket(socket.AF_UNIX) as listener:
        binding = daemon_main.Binding(listener, (1, 2))
        assert (await lifecycle._await_started(process, "installed", binding)).pid == 40
    cleanup.assert_not_awaited()


@unix_sockets
@needs_fcntl
def test_legacy_launch_cannot_lose_a_bound_listener_or_a_start_lock() -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir(parents=True)
    with layout.install_lock.open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(lifecycle.sockets.HomeOccupied), lifecycle.sockets.legacy_start_locks():
            pytest.fail("entered during an older launch")
    with socket.socket(socket.AF_UNIX) as old:
        old.bind(str(layout.install_socket))
        old.listen()
        with pytest.raises(lifecycle.sockets.HomeOccupied), lifecycle.sockets.legacy_start_locks():
            pytest.fail("entered while the older listener was serving")
        assert layout.install_socket.is_socket()


def test_legacy_slots_skip_the_install_address_while_home_owner_drains() -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir()
    layout.install_lock.touch()
    with lifecycle.sockets.claim_home():
        assert lifecycle.sockets.legacy_slots() == ()
    assert lifecycle.sockets.legacy_slots() == ((layout.install_socket, layout.install_lock),)


def test_legacy_profile_marker_survives_socket_loss_without_matching_reused_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "chrome/hearthd-example"
    profile.mkdir(parents=True)
    marker = profile / "hearth-owner.json"
    marker.write_text('{"pid": 12345}', encoding="utf-8")
    process = Mock()
    process.cmdline.return_value = ["python", "-m", "hearth.daemon"]
    process.status.return_value = "running"
    process.create_time.return_value = marker.stat().st_mtime - 1
    monkeypatch.setattr(processes.psutil, "Process", lambda pid: process)
    assert processes.marked_daemon_homes(tmp_path)
    process.create_time.return_value += 2
    assert not processes.marked_daemon_homes(tmp_path)


async def test_explicit_stop_waits_for_draining_owner_with_no_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir(parents=True)
    following = asyncio.Event()
    follow = shutdown_receipt.follow

    def observed(*args: Any) -> shutdown_receipt.Receipt | None:
        following.set()
        return follow(*args)

    monkeypatch.setattr(shutdown_receipt, "follow", observed)
    with ExitStack() as daemon:
        daemon.enter_context(lifecycle.sockets.claim_home())
        daemon.enter_context(shutdown_receipt.publish(layout.lock.with_suffix(".shutdown"), (1, 2)))
        stop = asyncio.create_task(lifecycle.stop_daemon())
        try:
            # Gone before `stop` looked, the daemon would rightly count as not running.
            await asyncio.wait_for(following.wait(), 10)
            await asyncio.sleep(0.1)
            assert not stop.done()
            daemon.close()
            assert await asyncio.wait_for(stop, 10)
        finally:
            stop.cancel()
            await asyncio.gather(stop, return_exceptions=True)


@unix_sockets
def test_unseen_legacy_install_with_a_live_listener_retires_the_owner() -> None:
    layout = daemon_paths.paths()
    other = layout.model_copy(update={"install_id": "11111111"})
    layout.lock.parent.mkdir(parents=True)
    other.install_lock.touch()
    with socket.socket(socket.AF_UNIX) as mine, socket.socket(socket.AF_UNIX) as legacy:
        mine.bind(str(layout.socket))
        identity = socket_identity(layout.socket)
        assert identity
        assert lifecycle.sockets.still_serving(layout.socket, identity)
        legacy.bind(str(other.install_socket))
        legacy.listen()
        assert not lifecycle.sockets.still_serving(layout.socket, identity)
        legacy.close()
        assert lifecycle.sockets.still_serving(layout.socket, identity)


@unix_sockets
async def test_foreign_probe_timeout_waits_for_a_confirmed_listener(monkeypatch) -> None:
    layout = daemon_paths.paths()
    other = layout.model_copy(update={"install_id": "11111111"})
    layout.lock.parent.mkdir()
    other.install_lock.touch()
    with socket.socket(socket.AF_UNIX) as mine, socket.socket(socket.AF_UNIX) as legacy:
        mine.bind(str(layout.socket))
        identity = socket_identity(layout.socket)
        assert identity
        legacy.bind(str(other.install_socket))
        legacy.listen()
        connect = socket.socket.connect
        with monkeypatch.context() as patch:
            patch.setattr(socket.socket, "connect", Mock(side_effect=TimeoutError))
            # Starting another daemon needs proof the address is free.
            with (
                pytest.raises(lifecycle.sockets.HomeOccupied),
                lifecycle.sockets.legacy_start_locks(),
            ):
                pytest.fail("started with an inconclusive foreign probe")

            async def next_tick(delay):
                assert not server.should_exit
                patch.setattr(socket.socket, "connect", connect)

            server = Mock(should_exit=False)
            tick = AsyncMock(side_effect=next_tick)
            patch.setattr(daemon_main.asyncio, "sleep", tick)
            await daemon_main._watch_listener(daemon_main.Binding(mine, identity), server)
            tick.assert_awaited_once()
            assert server.should_exit


@needs_symlinks
def test_legacy_lookup_uses_the_path_spelling_recorded_by_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ("long-name" * 14)
    home.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(home)
    monkeypatch.setenv("HEARTH_HOME", str(home))
    layout = daemon_paths.paths()
    layout.lock.parent.mkdir(parents=True)
    layout.install_lock.touch()
    monkeypatch.setattr(processes, "marked_daemon_homes", lambda _: (alias,))
    original = layout.model_copy(update={"home": alias})
    assert original.install_socket != layout.install_socket
    assert (original.install_socket, layout.install_lock) in lifecycle.sockets.legacy_slots()


# Windows keeps the old receipt; a stop there compares the daemon's identity in it
# (test_a_stop_waiter_learns_the_result_of_its_own_daemon).
@unix_sockets
def test_new_listener_cannot_acknowledge_stop_with_previous_receipt() -> None:
    layout = daemon_paths.paths()
    os.close(lifecycle._prepare_lock())
    receipt = layout.lock.with_suffix(".shutdown")
    with shutdown_receipt.publish(receipt, (1, 2)):
        pass
    binding = lifecycle.sockets.bind_listener()
    try:
        assert not receipt.exists()
    finally:
        binding.listener.close()
        lifecycle.sockets.release_listener(binding.identity)
