"""The Windows form of the daemon's address. `_HEARTH_LOOPBACK` runs it on every system."""

import asyncio
import socket
import stat
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest

from hearth.config.daemon_paths import paths
from hearth.daemon import __main__ as daemon_main
from hearth.daemon import lifecycle, loopback, shutdown_receipt, sockets
from hearth.daemon.token_guard import TokenGuard

IDENTITY = (3, 7)


@pytest.fixture(autouse=True)
def on_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("_HEARTH_LOOPBACK", "1")
    paths().lock.parent.mkdir(parents=True)


async def _answer(scope, receive, send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"private"})


@pytest.mark.parametrize(
    ("given", "status"),
    [
        ([], 401),
        ([("Authorization", "Bearer wrong")], 401),
        ([("Authorization", "right")], 401),
        ([("Authorization", "Bearer right"), ("Authorization", "Bearer wrong")], 401),
        ([("Authorization", "Bearer right")], 200),
    ],
)
async def test_only_the_token_opens_the_daemon(given, status) -> None:
    transport = httpx.ASGITransport(app=TokenGuard(_answer, "right"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        response = await client.get("/v1/health", headers=given)
    assert response.status_code == status
    assert (b"private" in response.content) == (status == 200)


async def _get(address: Path) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=loopback.transport(address), base_url="http://hearth", timeout=2
    ) as client:
        return await client.get("/")


async def test_nothing_is_sent_to_the_port_of_a_dead_or_closing_daemon() -> None:
    binding = sockets.bind_loopback("a")
    assert binding.endpoint is not None
    binding.listener.setblocking(False)
    with binding.listener:
        # No process holds the home: the port may belong to another program by now.
        with pytest.raises(httpx.ConnectError) as dead:
            await _get(paths().socket)
        assert lifecycle._no_listener(dead.value)
        with sockets.claim_home():
            loopback.close(paths().socket, binding.endpoint)
            with pytest.raises(httpx.ConnectError):
                await _get(paths().socket)
        with pytest.raises(BlockingIOError):
            binding.listener.accept()


def test_the_address_file_is_private_and_names_this_machine_only() -> None:
    binding = sockets.bind_loopback("a")
    with binding.listener:
        assert binding.listener.getsockname()[0] == "127.0.0.1"
        if sys.platform != "win32":  # there the folder's access list guards it
            assert stat.S_IMODE(paths().socket.stat().st_mode) == 0o600
        assert binding.endpoint is not None
        assert binding.endpoint.token not in repr(binding)


def test_closing_keeps_the_identity_and_spares_a_successor() -> None:
    first = sockets.bind_loopback("a")
    with first.listener:
        assert first.endpoint is not None
        loopback.close(paths().socket, first.endpoint)
        assert sockets.socket_identity(paths().socket) == first.identity
        second = sockets.bind_loopback("b")
        with second.listener:
            loopback.close(paths().socket, first.endpoint)
            sockets.release_listener(first.identity)
            assert loopback.read(paths().socket) == second.endpoint


@pytest.mark.parametrize("content", [b"", b'{"port": 80', b'{"port": 0, "token": "x"}'])
def test_an_unreadable_address_is_no_daemon(content: bytes) -> None:
    paths().socket.write_bytes(content)
    assert loopback.read(paths().socket) is None


@pytest.mark.parametrize("fails", [False, True])
def test_a_stop_waiter_learns_the_result_of_its_own_daemon(fails: bool) -> None:
    path = paths().lock.with_suffix(".shutdown")
    with shutdown_receipt.publish(path, (1, 1)):
        pass
    with ExitStack() as files:
        waiter = shutdown_receipt.follow(files, path, IDENTITY)
        late = shutdown_receipt.follow(files, path, None)
        assert waiter is not None
        assert late is not None
        with sockets.claim_home():
            assert waiter.status() == late.status() == b""
            try:
                with shutdown_receipt.publish(path, IDENTITY):
                    if fails:
                        raise OSError("the browser did not exit")
            except OSError:
                pass
            assert waiter.status() == (b"!" if fails else b"+")
            assert late.status() == b"", "the process still runs"
        assert late.status() == waiter.status()


def test_a_daemon_that_died_without_a_result_is_not_a_clean_stop() -> None:
    with ExitStack() as files:
        waiter = shutdown_receipt.follow(files, paths().lock.with_suffix(".shutdown"), IDENTITY)
        assert waiter is not None
        assert waiter.status() == b"!"


def test_a_stop_is_finished_when_the_process_released_the_home() -> None:
    with sockets.claim_home():
        assert not lifecycle._gone(paths().socket, IDENTITY)
    assert lifecycle._gone(paths().socket, IDENTITY)


_CLIENT = """
import asyncio, sys
from hearth.daemon.lifecycle import ensure_running, stop_daemon
if sys.argv[1] == "start":
    print(asyncio.run(ensure_running()).pid)
else:
    print(asyncio.run(stop_daemon()))
"""


async def _clients(*actions: str) -> list[str]:
    async def run(action: str) -> str:
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-P", "-c", _CLIENT, action),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, error = await asyncio.wait_for(process.communicate(), 60)
        assert process.returncode == 0, error.decode(errors="replace")
        return out.decode().strip()

    return list(await asyncio.gather(*(run(action) for action in actions)))


@pytest.mark.slow
async def test_one_daemon_serves_all_clients_and_is_replaced_after_a_crash() -> None:
    try:
        first = await _clients("start", "start", "start", "start")
        assert len(set(first)) == 1
        daemon = psutil.Process(int(first[0]))
        daemon.kill()
        daemon.wait(10)
        assert paths().socket.exists(), "a crash leaves the address behind"
        assert not paths().owner_active()
        second = await _clients("start", "start")
        assert len(set(second)) == 1
        assert second[0] != first[0]
        stopped = await _clients("stop", "stop")
        assert "True" in stopped
        # A finished stop means a finished process: an update may replace its files.
        assert not psutil.pid_exists(int(second[0]))
        assert not paths().socket.exists()
    finally:
        await _clients("stop")


@pytest.mark.slow
async def test_a_failed_start_reports_its_reason_at_once(tmp_path: Path) -> None:
    (paths().home / "chrome").write_text("a file where the daemon needs a folder", encoding="utf-8")
    with pytest.raises(lifecycle.DaemonUnavailable, match="Daemon startup failed"):
        await asyncio.wait_for(lifecycle.ensure_running(), 20)
    assert not paths().socket.exists()
    async with asyncio.timeout(5), lifecycle._startup_lock():
        pass


def test_another_program_cannot_take_the_port() -> None:
    with sockets.bind_loopback("a").listener as mine, socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(mine.getsockname())


async def test_a_listener_the_system_closed_ends_the_daemon() -> None:
    # On Windows asyncio closes the listening socket when one accept fails (a client killed
    # while it connects), and the process would hold the home without ever answering again.
    binding = sockets.bind_loopback("a")
    server = SimpleNamespace(should_exit=False)
    with sockets.claim_home():
        watcher = asyncio.create_task(daemon_main._watch_listener(binding, server))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        assert not server.should_exit
        binding.listener.close()
        await asyncio.wait_for(watcher, 3)
        assert server.should_exit
        assert loopback.read(paths().socket).closing  # type: ignore[union-attr]


async def test_a_start_cancelled_before_its_process_is_known_ends_that_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched, release, ended = threading.Event(), threading.Event(), []

    class Started:
        pid = 1

        def poll(self) -> int | None:
            return 1 if ended else None

        def terminate(self) -> None:
            ended.append("terminated")

        kill = terminate

        def wait(self, timeout: float | None = None) -> int:
            return 1

    def spawn(_pending: object) -> Started:
        launched.set()
        release.wait(5)
        return Started()

    monkeypatch.setattr(lifecycle.orphan_start, "spawn", spawn)
    start = asyncio.create_task(lifecycle._start_on_loopback("build", (), "hash"))
    await asyncio.to_thread(launched.wait, 5)
    start.cancel()
    await asyncio.sleep(0.05)
    assert not start.done()  # its caller holds the startup lock until the process is gone
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert ended == ["terminated"]


def test_an_address_file_nobody_may_read_is_no_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    def held(*_: object, **__: object) -> int:
        raise PermissionError("in use")  # a virus scanner that does not let go

    monkeypatch.setattr(loopback, "open_nofollow", held)
    assert loopback.read(paths().socket) is None


def test_an_address_file_held_open_does_not_fail_a_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    binding = sockets.bind_loopback("a")
    assert binding.endpoint is not None

    def held(*_: object) -> int:
        raise PermissionError("in use")

    with binding.listener:
        monkeypatch.setattr(loopback, "read", lambda _: binding.endpoint)
        monkeypatch.setattr(loopback, "open_nofollow", held)
        monkeypatch.setattr(loopback.sys, "platform", "linux")
        with pytest.raises(PermissionError):
            loopback.close(paths().socket, binding.endpoint)
        monkeypatch.setattr(loopback.sys, "platform", "win32")
        loopback.close(paths().socket, binding.endpoint)


@pytest.mark.parametrize("ends", [True, False])
async def test_a_daemon_that_breaks_connections_is_gone_once_it_frees_the_home(
    monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    # Windows resets the connections of a daemon that was ended a moment before it frees the
    # daemon's locks. The next call has to start another one, not report a broken connection.
    monkeypatch.setattr(lifecycle, "_ENDING_S", 5 if ends else 0.2)
    binding = sockets.bind_loopback("a")
    asked = []

    async def break_off(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append(1)
        writer.transport.abort()
        if ends and len(asked) == 3:
            process.close()

    with ExitStack() as process:
        process.enter_context(sockets.claim_home())
        async with await asyncio.start_server(break_off, sock=binding.listener):
            if ends:
                assert await lifecycle.probe_health() is None
                assert len(asked) == 3
            else:  # It still owns the home: nobody may start a second one.
                with pytest.raises(lifecycle.DaemonUnavailable, match="health check failed"):
                    await lifecycle.probe_health()


def test_a_refused_connection_is_known_by_its_class() -> None:
    refused = ConnectionRefusedError("[WinError 1225]")
    assert refused.errno is None
    assert lifecycle._no_listener(refused)
