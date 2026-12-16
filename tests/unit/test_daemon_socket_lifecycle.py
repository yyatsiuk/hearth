import asyncio
import os
import socket
import subprocess
import tempfile
import threading
from contextlib import ExitStack, nullcontext
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from hearth import __version__
from hearth.config.daemon_paths import uses_loopback
from hearth.daemon import __main__ as daemon_main
from hearth.daemon import client as client_module
from hearth.daemon import lifecycle, shutdown_receipt
from hearth.daemon.sockets import Binding, socket_identity
from hearth.tools.requests import Health
from tests.support.home_owner import loopback_address, running_daemon
from tests.support.platform import fcntl, needs_fcntl, unix_sockets


@unix_sockets
async def test_exiting_daemon_preserves_replacement_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        tempfile.TemporaryDirectory(dir=os.environ.get("HEARTH_HOME"), prefix="s-") as home,
        socket.socket(socket.AF_UNIX) as replacement,
    ):
        monkeypatch.setenv("HEARTH_HOME", home)
        layout = lifecycle.paths()

        class Server:
            def __init__(self, config: object) -> None:
                pass

            async def serve(self, sockets: list[socket.socket]) -> None:
                layout.socket.unlink()
                replacement.bind(str(layout.socket))
                replacement.listen()

        monkeypatch.setattr(daemon_main, "create_app", lambda *args: FastAPI())
        monkeypatch.setattr(daemon_main.uvicorn, "Server", Server)
        await daemon_main.serve()
        assert layout.socket.exists(), "old daemon removed the replacement listener"


@needs_fcntl
async def test_bind_and_unlink_hold_startup_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory(dir=os.environ.get("HEARTH_HOME"), prefix="s-") as home:
        monkeypatch.setenv("HEARTH_HOME", home)
        layout = lifecycle.paths()
        events: list[str] = []
        original_bind, original_unlink = socket.socket.bind, Path.unlink

        def locked(event: str) -> None:
            with layout.lock.open("a", encoding="utf-8") as stream, pytest.raises(BlockingIOError):
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            events.append(event)

        def bind(listener: socket.socket, address: str) -> None:
            locked("bind")
            original_bind(listener, address)

        def unlink(path: Path, missing_ok: bool = False) -> None:
            if path == layout.socket:
                locked("unlink")
            original_unlink(path, missing_ok=missing_ok)

        class Server:
            def __init__(self, config: object) -> None:
                pass

            async def serve(self, sockets: list[socket.socket]) -> None:
                pass

        monkeypatch.setattr(socket.socket, "bind", bind)
        monkeypatch.setattr(Path, "unlink", unlink)
        monkeypatch.setattr(daemon_main, "create_app", lambda *args: FastAPI())
        monkeypatch.setattr(daemon_main.uvicorn, "Server", Server)
        await daemon_main.serve()
        assert events == ["bind", "unlink"]


async def test_stop_waits_past_drain_and_engine_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    layout = lifecycle.paths()
    layout.socket.parent.mkdir(parents=True)
    layout.socket.touch()
    now = [0.0]

    async def health(*args: object) -> Health:
        return Health(version=__version__, build_id="b", pid=123)

    async def shutdown(*args: object, **kwargs: object) -> httpx.Response:
        return httpx.Response(200, request=httpx.Request("POST", "http://hearth/v1/shutdown"))

    async def sleep(delay: float) -> None:
        now[0] += 1
        if now[0] >= 25:
            layout.socket.unlink(missing_ok=True)
            daemon.close()

    monkeypatch.setattr(lifecycle, "probe_health", health)
    monkeypatch.setattr(httpx.AsyncClient, "post", shutdown)
    monkeypatch.setattr(lifecycle.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(lifecycle.asyncio, "sleep", sleep)
    with ExitStack() as daemon:
        if uses_loopback():
            # A daemon behind a Unix socket can be older than the home's lock and the receipt.
            daemon.enter_context(running_daemon())
        assert await lifecycle.stop_daemon()
    assert now[0] >= 25


async def test_busy_listener_refuses_unverified_request_without_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def timeout(*args: object, **kwargs: object) -> httpx.Response:
        raise httpx.ReadTimeout("connected but busy")

    def no_spawn(*args: object) -> None:
        raise AssertionError("busy listener must not be replaced")

    monkeypatch.setattr(httpx.AsyncClient, "get", timeout)
    monkeypatch.setattr(lifecycle, "_spawn", no_spawn)
    monkeypatch.setattr(lifecycle, "BUSY_PATIENCE_S", 0)  # the wait itself is tested below
    with pytest.raises(lifecycle.DaemonBusy):
        await lifecycle.ensure_running()


@pytest.mark.parametrize("ask", ["ensure_running", "daemon_status"])
@pytest.mark.parametrize("late_answers", [2, 1000])
async def test_client_waits_for_a_busy_daemon_before_it_gives_up(
    monkeypatch: pytest.MonkeyPatch, late_answers: int, ask: str
) -> None:
    # A daemon under heavy use answered health after up to 17 s (2026-11-18); a client that
    # stops at the first late answer reports a live daemon as unavailable.
    settings = lifecycle.Settings()
    now, probes = [0.0], [0]

    async def probe() -> Health:
        probes[0] += 1
        if probes[0] <= late_answers:
            raise lifecycle.DaemonBusy("busy")
        return Health(version=__version__, build_id=lifecycle.LOADED_BUILD, pid=5).model_copy(
            update={
                "policy_identity": settings.policy_identity,
                "policy_hash": settings.policy_hash,
            }
        )

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a busy daemon must not be stopped or replaced")

    monkeypatch.setattr(lifecycle, "probe_health", probe)
    monkeypatch.setattr(lifecycle.asyncio, "sleep", sleep)
    monkeypatch.setattr(lifecycle.time, "monotonic", lambda: now[0])
    for name in ("_spawn", "replace_daemon", "stop_daemon"):
        monkeypatch.setattr(lifecycle, name, forbidden)
    if late_answers == 2:
        assert (await getattr(lifecycle, ask)()).pid == 5
    else:
        with pytest.raises(lifecycle.DaemonBusy):
            await getattr(lifecycle, ask)()
        assert lifecycle.BUSY_PATIENCE_S <= now[0] < lifecycle.BUSY_PATIENCE_S + 1


@pytest.mark.parametrize("recovers", [True, False])
async def test_request_reconnects_once_when_connection_drops(
    monkeypatch: pytest.MonkeyPatch, recovers: bool
) -> None:
    attempts, ensured = 0, 0

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1 or not recovers:
            raise httpx.ConnectError("connection dropped", request=request)
        return httpx.Response(200, json={"ok": True})

    async def ensure() -> None:
        nonlocal ensured
        ensured += 1

    monkeypatch.setattr(client_module, "ensure_running", ensure)
    service = client_module.ServiceClient()
    await service._http.aclose()
    service._http = httpx.AsyncClient(
        transport=httpx.MockTransport(transport), base_url="http://hearth"
    )
    try:
        if recovers:
            assert await service.request("GET", "/v1/stats") == {"ok": True}
        else:
            with pytest.raises(lifecycle.DaemonUnavailable):
                await service.request("GET", "/v1/stats")
        # Each attempt verifies policy identity, including persistent-connection requests.
        assert attempts == 2 and ensured == 2
    finally:
        await service._http.aclose()


async def test_stateful_request_is_not_replayed_after_ambiguous_response_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.RemoteProtocolError("response lost after job accepted", request=request)

    async def ensure() -> None:
        pass

    monkeypatch.setattr(client_module, "ensure_running", ensure)
    service = client_module.ServiceClient()
    await service._http.aclose()
    service._http = httpx.AsyncClient(
        transport=httpx.MockTransport(transport), base_url="http://hearth"
    )
    try:
        with pytest.raises(client_module.ServiceError, match="RemoteProtocolError"):
            await service.request("POST", "/v1/crawl")
        assert attempts == 1
    finally:
        await service._http.aclose()


def test_spawn_reaps_exited_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reaped = threading.Event()

    class Process:
        def wait(self) -> int:
            reaped.set()
            return 0

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda *args, **kwargs: Process())
    lifecycle._spawn()
    assert reaped.wait(1), "long-lived client must reap the exited daemon child"


@unix_sockets
async def test_failed_start_kills_reaps_and_cleans_socket_without_masking_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = []

    class Process:
        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            events.append("terminate")

        def kill(self) -> None:
            events.append("kill")

        def wait(self, timeout: float) -> int:
            events.append("wait")
            if "kill" not in events:
                raise subprocess.TimeoutExpired("daemon", timeout)
            return 0

    async def unhealthy() -> None:
        raise lifecycle.DaemonUnavailable("original startup failure")

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setattr(lifecycle, "probe_health", unhealthy)
    monkeypatch.setattr(
        lifecycle.sockets, "release_listener", lambda *args: events.append("unlink")
    )
    with (
        socket.socket(socket.AF_UNIX) as listener,
        pytest.raises(lifecycle.DaemonUnavailable, match="original startup failure"),
    ):
        await lifecycle._await_started(Process(), "expected", Binding(listener, (1, 2)))
    assert events == ["terminate", "wait", "kill", "wait", "unlink"]


async def test_one_shot_request_checks_the_daemon_once_and_presents_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = []

    async def ensure() -> None:
        checks.append("health")

    async def policy() -> str:
        return "expected-policy"

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/stats"
        assert request.headers["X-Hearth-Policy"] == "expected-policy"
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(client_module, "ensure_running", ensure)
    monkeypatch.setattr(client_module, "presented_policy_hash", policy)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(handle))
    with loopback_address() if uses_loopback() else nullcontext():
        assert await client_module._request_once("GET", "/v1/stats", None) == {"ok": True}
    assert checks == ["health"]


# On Windows a second daemon waits until the first one's process is gone
# (test_one_daemon_per_home.py), and a stop reads its receipt by the daemon's identity
# (test_loopback_daemon.py).
@unix_sockets
async def test_stop_waits_for_old_browser_after_socket_replacement(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    layout = lifecycle.paths()
    layout.socket.parent.mkdir(parents=True)
    layout.socket.touch()
    identity = socket_identity(layout.socket)
    layout.lock.parent.mkdir(parents=True, exist_ok=True)
    receipt = layout.lock.with_suffix(".shutdown")

    async def health(*args: object) -> Health:
        return Health(version=__version__, build_id="b", pid=123)

    with ExitStack() as old:
        old.enter_context(shutdown_receipt.publish(receipt, identity))
        posted = asyncio.Event()

        async def replace(*args, **kwargs) -> httpx.Response:
            replacement = layout.socket.with_suffix(".new")
            replacement.touch()
            replacement.replace(layout.socket)
            posted.set()
            return httpx.Response(200, request=httpx.Request("POST", "http://hearth/v1/shutdown"))

        monkeypatch.setattr(lifecycle, "probe_health", health)
        monkeypatch.setattr(httpx.AsyncClient, "post", replace)
        task = asyncio.create_task(lifecycle.stop_daemon())
        try:
            await asyncio.wait_for(posted.wait(), 10)
            with shutdown_receipt.publish(receipt, socket_identity(layout.socket)):
                await asyncio.sleep(0.15)
                assert not task.done()
                old.close()
                assert await asyncio.wait_for(task, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
