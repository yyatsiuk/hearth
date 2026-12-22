"""Cross-process daemon startup and replacement under an exclusive lock."""

import asyncio
import errno
import json
import logging
import os
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

import httpx
from pydantic import ValidationError

from hearth import __version__
from hearth.cleanup import finish_cleanup
from hearth.config import PolicyIdentity, Settings
from hearth.config.child import child_context
from hearth.config.daemon_paths import uses_loopback
from hearth.config.private_files import private_file_opener
from hearth.daemon import login_session, loopback, orphan_start, shutdown_receipt, sockets, stale
from hearth.daemon.build import LOADED_BUILD, build_id
from hearth.daemon.orphan_start import Pending, Process
from hearth.daemon.sockets import Binding, bind_listener, paths, socket_identity
from hearth.daemon.stopping import REFUSED_HEADER, STOP_HEADER, Presented, identity_token
from hearth.egress.http import BoundedTransport
from hearth.system.files import open_nofollow, owned_by_user, private_mode
from hearth.system.locks import try_lock, unlock
from hearth.tools.error_text import SESSION_OUTDATED
from hearth.tools.requests import Health
from hearth.tools.service_errors import DaemonUnavailable as DaemonUnavailable  # noqa: PLC0414

logger = logging.getLogger(__name__)

# Whether the daemon that last answered health in this task outlived its login session. It
# travels in a header beside the reply, because clients reject unknown health fields.
_daemon_session_ended: ContextVar[bool] = ContextVar("daemon_session_ended", default=False)


class DaemonBusy(DaemonUnavailable):
    """A listener accepted the health request but did not answer within its short budget."""


class SessionOutdated(DaemonUnavailable):
    """This client holds older code than the installed one and could not follow the update."""

    def __init__(self) -> None:
        # Shown to the calling agent as it is: no path, no daemon output.
        super().__init__(SESSION_OUTDATED)


def lifecycle_action(
    socket_exists: bool,
    health: Health | None,
    expected_build: str,
    expected_version: str,
    expected_policy: tuple[PolicyIdentity, ...] = (),
    expected_policy_hash: str = "",
    outlived_session: bool = False,
) -> Literal["connect", "start", "replace", "remove_stale"]:
    if health is not None:
        return (
            "connect"
            if (health.build_id, health.version) == (expected_build, expected_version)
            and health.policy_identity == expected_policy
            and health.policy_hash == expected_policy_hash
            and health.policy_error is None
            and not outlived_session
            else "replace"
        )
    return "remove_stale" if socket_exists else "start"


# Windows resets the connections of a process that was ended a moment before it frees its
# locks, and until then the process still looks like the owner of the home.
_ENDING_S = 2.0

# On Windows a virus scanner reads every module the first time a new install runs, and on a Mac
# under heavy load a start took 15.4 s (2026-12-21). A daemon that exits is reported at once.
_START_S = 45


async def probe_health(socket: Path | None = None) -> Health | None:
    if socket is None:
        health = await probe_health(paths().socket)
        if health is None:
            for address, _ in await asyncio.to_thread(sockets.legacy_slots):
                if health := await probe_health(address):
                    return health
        return health
    deadline = time.monotonic() + _ENDING_S
    while True:
        try:
            return await _ask_health(socket)
        except DaemonUnavailable as exc:
            broken = isinstance(
                exc.__cause__, (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
            )
            if not (broken and uses_loopback()) or time.monotonic() >= deadline:
                raise
        await asyncio.sleep(0.05)


async def _ask_health(socket: Path) -> Health | None:
    _daemon_session_ended.set(False)
    transport = BoundedTransport(loopback.transport(socket))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://hearth", timeout=1
    ) as client:
        try:
            response = await client.get("/v1/health")
            response.raise_for_status()
            health = Health.model_validate(response.json())
            _daemon_session_ended.set(
                response.headers.get(login_session.HEADER) == login_session.ENDED
            )
            return health
        except httpx.ReadTimeout as exc:
            raise DaemonBusy("Daemon health check connected; listener is busy") from exc
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            if isinstance(exc, httpx.ConnectError) and _no_listener(exc):
                return None
            raise DaemonUnavailable(
                f"Daemon health check failed ({type(exc).__name__}); socket left intact"
            ) from exc


async def _outlived(health: Health | None) -> bool:
    """Whether the daemon that just answered outlived its login session and this client did not.

    A replacement inherits this client's session, so only a client in a live session can
    start one that reaches Chrome; any other client keeps the daemon it found.
    """
    return (
        health is not None and _daemon_session_ended.get() and await login_session.ended() is False
    )


def _no_listener(error: BaseException) -> bool:
    cause: BaseException | None = error
    while cause is not None:
        # By class too: asyncio on Windows can refuse with another number (WinError 1225).
        if isinstance(cause, (FileNotFoundError, ConnectionRefusedError)) or (
            isinstance(cause, OSError) and cause.errno in (errno.ENOENT, errno.ECONNREFUSED)
        ):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, mode=private_mode(path), exist_ok=True)
    # A deep home puts the socket under shared /tmp; refuse a directory someone planted.
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not owned_by_user(info):
        raise DaemonUnavailable(f"{path} is not a directory owned by this user")
    path.chmod(0o700)


def _prepare_lock(lock: Path | None = None) -> int:
    layout = paths()
    for directory in dict.fromkeys(
        (layout.lock.parent, layout.socket.parent, layout.install_socket.parent)
    ):
        _private_directory(directory)
    return open_nofollow(lock or layout.lock, os.O_CREAT | os.O_RDWR)


@asynccontextmanager
async def _startup_lock(lock: Path | None = None) -> AsyncIterator[None]:
    descriptor = _prepare_lock(lock)
    # On loopback the holder keeps the lock until its daemon answers.
    deadline = time.monotonic() + (_START_S + 5 if uses_loopback() else 15)
    try:
        while not try_lock(descriptor):
            if time.monotonic() >= deadline:
                raise DaemonUnavailable("Timed out waiting for the daemon startup lock")
            await asyncio.sleep(0.05)
        yield
    finally:
        unlock(descriptor)
        os.close(descriptor)


def _spawn(binding: Binding | None = None, owners: tuple[int, ...] = ()) -> subprocess.Popen[bytes]:
    layout = paths()
    layout.stderr_file.parent.mkdir(parents=True, exist_ok=True)
    context = child_context()
    descriptors: tuple[int, ...] = ()
    if binding is not None:
        descriptors = (binding.listener.fileno(),)
        context["env"]["HEARTH_LISTENER_FD"] = str(descriptors[0])
        context["env"]["HEARTH_LISTENER_ID"] = ":".join(str(n) for n in binding.identity)
    if owners:
        context["env"]["HEARTH_OWNER_FDS"] = ",".join(map(str, owners))
        descriptors += owners
    with open(layout.stderr_file, "wb", opener=private_file_opener) as log:
        process = subprocess.Popen(  # noqa: S603 - local interpreter and owned data directory
            [sys.executable, "-P", "-m", "hearth.daemon", "--home", str(layout.home)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
            pass_fds=descriptors,
            **context,
        )
    # A long-lived MCP client must reap its child after idle exit.
    threading.Thread(target=process.wait, name="hearthd-reaper", daemon=True).start()
    return process


def _startup_error() -> str:
    try:
        with paths().stderr_file.open(encoding="utf-8") as stream:
            message = "".join(deque(stream, maxlen=20)).strip()
        if message:
            return message
    except FileNotFoundError:
        pass
    try:
        with paths().log_file.open(encoding="utf-8") as stream:
            lines = deque(stream, maxlen=20)
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("operation") == "startup":
                return str(record.get("reason", "Daemon startup failed"))
    except OSError:
        logger.warning({"operation": "diagnostic", "event": "startup_log_unreadable"})
    return f"Daemon failed to start. Check {paths().log_file}"


type _StopReceipt = tuple[Path, sockets.Identity | None, shutdown_receipt.Receipt | None]


async def _request_shutdown(
    expected_pid: int | None, headers: dict[str, str], files: ExitStack
) -> _StopReceipt | None:
    async with _startup_lock():
        layout = paths()
        receipt = await _shutdown_at(layout.socket, layout.lock, expected_pid, headers, files)
        if receipt is None:
            for address, lock in await asyncio.to_thread(sockets.legacy_slots):
                # An older install coordinates its probe, shutdown and unlink on this lock.
                async with _startup_lock(lock):
                    receipt = await _shutdown_at(address, lock, expected_pid, headers, files)
                if receipt is not None:
                    break
        if receipt is None and expected_pid is None and sockets.owner_active():
            # Uvicorn already closed the listener. Follow this generation through
            # browser teardown, even if its shared address has also been unlinked.
            draining = shutdown_receipt.follow(files, layout.lock.with_suffix(".shutdown"), None)
            if draining is None:
                raise DaemonBusy("The daemon still owns this home but has no shutdown receipt")
            return layout.socket, None, draining
        return receipt


async def _shutdown_at(
    address: Path, lock: Path, expected_pid: int | None, headers: dict[str, str], files: ExitStack
) -> _StopReceipt | None:
    identity = socket_identity(address)
    if identity is None:
        return None
    try:
        health = await probe_health(address)
        if health is None or (expected_pid is not None and health.pid != expected_pid):
            return None
    except DaemonBusy:
        if expected_pid is not None:
            return None  # Another starter may have replaced the old owner already.
    receipt = shutdown_receipt.follow(files, lock.with_suffix(".shutdown"), identity)
    transport = BoundedTransport(loopback.transport(address))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://hearth", timeout=10
    ) as client:
        try:
            response = await client.post("/v1/shutdown", headers=headers)
            if response.headers.get(REFUSED_HEADER) == "1":
                raise DaemonUnavailable("The running daemon refused to be replaced")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise DaemonUnavailable(f"Daemon shutdown failed: {type(exc).__name__}") from exc
    return address, identity, receipt


async def stop_daemon(*, expected_pid: int | None = None) -> bool:
    """Stop the daemon because the person asked for it."""
    return await _stop(expected_pid, {STOP_HEADER: "user"})


async def replace_daemon(*, expected_pid: int, presented: Presented) -> bool:
    """Stop a daemon this client cannot use, with the proof the daemon asks for."""
    return await _stop(expected_pid, presented.headers())


async def _stop(expected_pid: int | None, headers: dict[str, str]) -> bool:
    with ExitStack() as files:
        answer = await _request_shutdown(expected_pid, headers, files)
        if answer is None:
            return False
        address, identity, receipt = answer
        # A concurrent caller can remove the old socket while Uvicorn drains requests.
        # Only the old daemon can acknowledge that its browser teardown actually finished.
        deadline = time.monotonic() + 45
        finished = receipt is None
        while time.monotonic() < deadline:
            if receipt and not finished:
                status = receipt.status()
                if status == b"!":
                    raise DaemonUnavailable("Daemon could not verify browser shutdown")
                finished = status == b"+"
            if finished and await asyncio.to_thread(_gone, address, identity):
                return True
            await asyncio.sleep(0.05)
        raise DaemonUnavailable("Daemon did not finish shutdown within 45 seconds")


def _gone(address: Path, identity: sockets.Identity | None) -> bool:
    current = socket_identity(address)
    if uses_loopback() and current is None:
        # The process still exits, and Windows keeps its program files locked until then:
        # an update right after `hearth daemon stop` would fail.
        return not sockets.owner_active()
    return identity is None or current != identity


async def _await_started(
    process: Process,
    expected: str,
    binding: Binding | Pending,
    expected_policy: tuple[PolicyIdentity, ...] | None = None,
    expected_policy_hash: str = "",
) -> Health:
    deadline = time.monotonic() + _START_S
    try:
        while time.monotonic() < deadline:
            try:
                health = await probe_health()
            except DaemonBusy:
                health = None
            if health is not None:
                if not _started(health, process, binding):
                    raise DaemonUnavailable("Another daemon answered during startup")
                if (health.build_id, health.version) != (expected, __version__):
                    raise DaemonUnavailable("Package changed during startup; retry the request")
                if expected_policy is not None and (
                    health.policy_identity != expected_policy
                    or health.policy_hash != expected_policy_hash
                    or health.policy_error
                ):
                    raise DaemonUnavailable("Policy changed during startup; retry the request")
                return health
            if process.poll() is not None:
                raise DaemonUnavailable(await asyncio.to_thread(_startup_error))
            await asyncio.sleep(0.1)
        raise DaemonUnavailable(f"Daemon did not become healthy within {_START_S} seconds")
    except BaseException:
        await _cleanup_failed_start(process, binding)
        raise


def _started(health: Health, process: Process, binding: Binding | Pending) -> bool:
    """Whether the daemon that answered is the child this client started."""
    if isinstance(binding, Pending):
        return binding.answered()
    return health.pid == process.pid


async def _abandon(spawning: asyncio.Task[Process], binding: Pending) -> None:
    with suppress(OSError):  # it never started
        await _cleanup_failed_start(await spawning, binding)


async def _cleanup_failed_start(process: Process, binding: Binding | Pending) -> None:
    try:
        if process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.error(
            {
                "operation": "diagnostic",
                "event": "startup_cleanup_failed",
                "reason": type(exc).__name__,
            }
        )
    finally:
        if isinstance(binding, Pending):
            # The caller still holds the startup lock.
            await asyncio.to_thread(orphan_start.unlink_stale)
        else:
            async with _startup_lock():
                await asyncio.to_thread(sockets.release_listener, binding.identity)


# A daemon that accepts the health request and answers late is alive and busy. Under heavy
# use it answered after up to 17 s (29 late answers in one hour, 2026-11-18), and every
# call that met it was reported as "daemon unavailable". Wait this long before giving up.
BUSY_PATIENCE_S = 12.0


async def _patient[T](ask: Callable[[], Awaitable[T]]) -> T:
    deadline = time.monotonic() + BUSY_PATIENCE_S
    while True:
        try:
            return await ask()
        except DaemonBusy:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.5)


async def ensure_running() -> Health:
    return await _patient(_ensure_once)


async def daemon_status() -> Health | None:
    """The health of the daemon that runs now, or None. Never starts or replaces one."""
    return await _patient(probe_health)


async def _ensure_once() -> Health:
    expected = await asyncio.to_thread(build_id)
    if expected != LOADED_BUILD:
        return await _ensure_through_installed_code(expected)
    settings = await asyncio.to_thread(Settings)
    # A busy daemon must not be replaced, but it also cannot authorize an unverified request.
    return await _ensure_running(expected, settings.policy_identity, settings.policy_hash)


async def _ensure_running(
    expected: str, expected_policy: tuple[PolicyIdentity, ...], expected_policy_hash: str
) -> Health:
    drain_deadline = time.monotonic() + 45
    while True:
        health = await probe_health()
        if (
            health is not None
            and lifecycle_action(
                True,
                health,
                expected,
                __version__,
                expected_policy,
                expected_policy_hash,
                await _outlived(health),
            )
            == "connect"
        ):
            return health
        async with _startup_lock():
            health = await probe_health()
            action = lifecycle_action(
                await asyncio.to_thread(os.path.lexists, paths().socket),
                health,
                expected,
                __version__,
                expected_policy,
                expected_policy_hash,
                await _outlived(health),
            )
            if action == "connect":
                assert health is not None
                return health
            if action != "replace":
                try:
                    if uses_loopback():
                        return await _start_on_loopback(
                            expected, expected_policy, expected_policy_hash
                        )
                    process, binding = await _start_in_home(remove_stale=action == "remove_stale")
                except sockets.HomeOccupied:
                    if time.monotonic() >= drain_deadline:
                        raise
                    # The exiting daemon needs the startup lock for its final unlink.
                    process = None
        if action == "replace":
            assert health is not None
            # Old owner needs the lock to unlink.
            await replace_daemon(
                expected_pid=health.pid,
                presented=Presented(
                    expected, expected_policy_hash, identity_token(expected_policy)
                ),
            )
        elif process is None:
            await asyncio.sleep(0.1)
        else:
            return await _await_started(
                process, expected, binding, expected_policy, expected_policy_hash
            )


async def _start_in_home(*, remove_stale: bool) -> tuple[subprocess.Popen[bytes], Binding]:
    # No await between binding the socket and handing the descriptors to the child:
    # cancellation must not leave a background spawn racing with socket cleanup.
    with sockets.claim_home() as owner, sockets.legacy_start_locks() as foreign:
        if await asyncio.to_thread(sockets.previous_process_alive):
            raise sockets.HomeOccupied("A previous daemon is still using this home")
        if remove_stale:
            paths().socket.unlink(missing_ok=True)
        # A crashed daemon can leave its install address behind. We have checked
        # for a live legacy owner as well as acquiring the modern lifetime lock.
        if paths().install_socket.is_socket():
            paths().install_socket.unlink()
        binding = bind_listener()
        try:
            return _spawn(binding, (owner, *foreign)), binding
        except BaseException:
            sockets.release_listener(binding.identity)
            raise
        finally:
            binding.listener.close()


async def _start_on_loopback(
    expected: str, expected_policy: tuple[PolicyIdentity, ...], expected_policy_hash: str
) -> Health:
    """Start a daemon that binds its own address; the caller holds the startup lock.

    The lock stays held until the daemon answers. Otherwise a second client could start
    another one before the first has taken the home.
    """
    if sockets.owner_active():
        raise sockets.HomeOccupied("The previous daemon still owns this home")
    orphan_start.unlink_stale()
    binding = Pending()
    spawning = asyncio.create_task(asyncio.to_thread(orphan_start.spawn, binding))
    try:
        process = await asyncio.shield(spawning)
    except asyncio.CancelledError:
        # The thread goes on. Left alone, its daemon would come up after the lock is free and
        # meet the one the next client starts.
        await finish_cleanup(_abandon(spawning, binding))
        raise
    return await _await_started(process, expected, binding, expected_policy, expected_policy_hash)


async def _ensure_through_installed_code(installed: str) -> Health:
    """The path of a client that holds older code than the installed one.

    Its own settings code cannot say which fingerprint the daemon should have, so it never
    stops, starts or cleans up a daemon itself (hearth.daemon.stale). The installed code
    does that in a child process and says which fingerprint to present.
    """
    known = stale.remembered(installed)
    if known is not None:
        health = await _probe_as_outdated()
        if health is not None and _serves(health, installed, known):
            return health
    try:
        answer = await stale.ask_installed_code()
    except stale.Unanswered as exc:
        kind = type(exc.__cause__ or exc).__name__
        logger.warning({"operation": "diagnostic", "event": "update_not_followed", "reason": kind})
        raise SessionOutdated from exc
    stale.remember(answer)
    health = await _probe_as_outdated()
    if health is None or not _serves(health, answer.build, answer.policy_hash):
        raise DaemonUnavailable("Daemon changed during startup; retry the request")
    return health


def _serves(health: Health, build: str, policy_hash: str) -> bool:
    return (health.build_id, health.policy_hash, health.policy_error) == (build, policy_hash, None)


async def _probe_as_outdated() -> Health | None:
    try:
        return await probe_health()
    except DaemonBusy:
        raise
    except DaemonUnavailable as exc:
        # Older code may not understand the answer of a newer daemon.
        raise SessionOutdated from exc


async def presented_policy_hash() -> str:
    """The fingerprint this client sends with a request."""
    installed = await asyncio.to_thread(build_id)
    if installed == LOADED_BUILD:
        return (await asyncio.to_thread(Settings)).policy_hash
    known = stale.last_answer(installed)
    if known is None:
        raise SessionOutdated
    return known
