"""Cross-process daemon startup and replacement under an exclusive flock."""

import asyncio
import errno
import fcntl
import json
import logging
import os
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import BinaryIO, Literal

import httpx
from pydantic import ValidationError

from hearth import __version__
from hearth.config import Settings
from hearth.daemon import shutdown_receipt, stale
from hearth.daemon.build import LOADED_BUILD, build_id
from hearth.daemon.http import BoundedTransport
from hearth.daemon.logging import private_log_opener
from hearth.daemon.one_shot import DaemonUnavailable as DaemonUnavailable  # noqa: PLC0414
from hearth.daemon.paths import paths
from hearth.daemon.schemas import Health
from hearth.daemon.sockets import Binding, bind_listener, socket_identity, unlink_owned
from hearth.daemon.stopping import REFUSED_HEADER, STOP_HEADER, Presented, identity_token
from hearth.policy_files import PolicyIdentity

logger = logging.getLogger(__name__)


class DaemonBusy(DaemonUnavailable):
    """A listener accepted the health request but did not answer within its short budget."""


class SessionOutdated(DaemonUnavailable):
    """This client holds older code than the installed one and could not follow the update."""

    def __init__(self) -> None:
        # Shown to the calling agent as it is: no path, no daemon output.
        super().__init__(
            "hearth was updated while this session was open, and this session's hearth "
            "server could not follow the update. Reconnect hearth in this session, or "
            "start a new session."
        )


def lifecycle_action(
    socket_exists: bool,
    health: Health | None,
    expected_build: str,
    expected_version: str,
    expected_policy: tuple[PolicyIdentity, ...] = (),
    expected_policy_hash: str = "",
) -> Literal["connect", "start", "replace", "remove_stale"]:
    if health is not None:
        return (
            "connect"
            if (health.build_id, health.version) == (expected_build, expected_version)
            and health.policy_identity == expected_policy
            and health.policy_hash == expected_policy_hash
            and health.policy_error is None
            else "replace"
        )
    return "remove_stale" if socket_exists else "start"


async def probe_health(socket: Path | None = None) -> Health | None:
    transport = BoundedTransport(
        httpx.AsyncHTTPTransport(uds=str(socket or paths().socket), verify=False)
    )
    async with httpx.AsyncClient(
        transport=transport, base_url="http://hearth", timeout=1
    ) as client:
        try:
            response = await client.get("/v1/health")
            response.raise_for_status()
            return Health.model_validate(response.json())
        except httpx.ReadTimeout as exc:
            raise DaemonBusy("Daemon health check connected; listener is busy") from exc
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            if isinstance(exc, httpx.ConnectError) and _no_listener(exc):
                return None
            raise DaemonUnavailable(
                f"Daemon health check failed ({type(exc).__name__}); socket left intact"
            ) from exc


def _no_listener(error: BaseException) -> bool:
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, OSError) and cause.errno in (errno.ENOENT, errno.ECONNREFUSED):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    # A deep home puts the socket under shared /tmp; refuse a directory someone planted.
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise DaemonUnavailable(f"{path} is not a directory owned by this user")
    path.chmod(0o700)


def _prepare_lock() -> int:
    layout = paths()
    for directory in dict.fromkeys((layout.lock.parent, layout.socket.parent)):
        _private_directory(directory)
    return os.open(layout.lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)


@asynccontextmanager
async def _startup_lock() -> AsyncIterator[None]:
    descriptor = await asyncio.to_thread(_prepare_lock)
    deadline = time.monotonic() + 15
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise DaemonUnavailable(
                        "Timed out waiting for the daemon startup lock"
                    ) from None
                await asyncio.sleep(0.05)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _spawn(binding: Binding | None = None) -> subprocess.Popen[bytes]:
    layout = paths()
    layout.stderr_file.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    descriptors: tuple[int, ...] = ()
    if binding is not None:
        descriptors = (binding.listener.fileno(),)
        environment["HEARTH_LISTENER_FD"] = str(descriptors[0])
        environment["HEARTH_LISTENER_ID"] = ":".join(str(n) for n in binding.identity)
    with open(layout.stderr_file, "wb", opener=private_log_opener) as log:
        process = subprocess.Popen(  # noqa: S603 - local interpreter and owned data directory
            [sys.executable, "-m", "hearth.daemon", "--home", str(layout.home)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
            pass_fds=descriptors,
            env=environment,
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


async def _request_shutdown(
    expected_pid: int | None, headers: dict[str, str], files: ExitStack
) -> tuple[tuple[int, int], BinaryIO | None] | None:
    async with _startup_lock():
        identity = await asyncio.to_thread(socket_identity, paths().socket)
        try:
            health = await probe_health()
            if health is None or (expected_pid is not None and health.pid != expected_pid):
                return None
        except DaemonBusy:
            if expected_pid is not None:
                return None  # Another starter may have replaced the old owner already.
        receipt = shutdown_receipt.follow(files, paths().lock.with_suffix(".shutdown"), identity)
        transport = BoundedTransport(
            httpx.AsyncHTTPTransport(uds=str(paths().socket), verify=False)
        )
        async with httpx.AsyncClient(
            transport=transport, base_url="http://hearth", timeout=10
        ) as client:
            try:
                response = await client.post("/v1/shutdown", headers=headers)
                if response.headers.get(REFUSED_HEADER) == "1":
                    # The daemon is the judge of who may stop it (hearth.daemon.stopping).
                    raise DaemonUnavailable("The running daemon refused to be replaced")
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise DaemonUnavailable(f"Daemon shutdown failed: {type(exc).__name__}") from exc
        return (identity, receipt) if identity is not None else None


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
        identity, receipt = answer
        # A concurrent caller can remove the old socket while Uvicorn drains requests.
        # Only the old daemon can acknowledge that its browser teardown actually finished.
        deadline = time.monotonic() + 45
        finished = receipt is None
        while time.monotonic() < deadline:
            if receipt and not finished:
                status = receipt.read(1)
                if status == b"!":
                    raise DaemonUnavailable("Daemon could not verify browser shutdown")
                finished = status == b"+"
            if finished and await asyncio.to_thread(socket_identity, paths().socket) != identity:
                return True
            await asyncio.sleep(0.05)
        raise DaemonUnavailable("Daemon did not finish shutdown within 45 seconds")


async def _await_started(
    process: subprocess.Popen[bytes],
    expected: str,
    binding: Binding,
    expected_policy: tuple[PolicyIdentity, ...] | None = None,
    expected_policy_hash: str = "",
) -> Health:
    deadline = time.monotonic() + 15
    try:
        while time.monotonic() < deadline:
            try:
                health = await probe_health()
            except DaemonBusy:
                health = None
            if health is not None:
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
        raise DaemonUnavailable("Daemon did not become healthy within 15 seconds")
    except BaseException:
        await _cleanup_failed_start(process, binding)
        raise


async def _cleanup_failed_start(process: subprocess.Popen[bytes], binding: Binding) -> None:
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
        async with _startup_lock():
            await asyncio.to_thread(unlink_owned, paths().socket, binding.identity)


# A daemon that accepts the health request and answers late is alive and busy. Under heavy
# use it answered after up to 17 s (29 late answers in one hour, 2026-11-18), and every
# call that met it was reported as "daemon unavailable". Wait this long before giving up.
BUSY_PATIENCE_S = 12.0


async def ensure_running() -> Health:
    deadline = time.monotonic() + BUSY_PATIENCE_S
    while True:
        try:
            return await _ensure_once()
        except DaemonBusy:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.5)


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
    while True:
        health = await probe_health()
        if (
            health is not None
            and lifecycle_action(
                True, health, expected, __version__, expected_policy, expected_policy_hash
            )
            == "connect"
        ):
            return health
        async with _startup_lock():
            health = await probe_health()
            action = lifecycle_action(
                await asyncio.to_thread(paths().socket.exists),
                health,
                expected,
                __version__,
                expected_policy,
                expected_policy_hash,
            )
            if action == "connect":
                assert health is not None
                return health
            if action != "replace":
                if action == "remove_stale":
                    await asyncio.to_thread(paths().socket.unlink, missing_ok=True)
                # Listen under the lock before spawning. Other clients can connect while
                # this child initializes, and the child never waits on its parent's lock.
                binding = await asyncio.to_thread(bind_listener)
                try:
                    process = await asyncio.to_thread(_spawn, binding)
                except BaseException:
                    await asyncio.to_thread(unlink_owned, paths().socket, binding.identity)
                    raise
                finally:
                    binding.listener.close()
        if action == "replace":
            assert health is not None
            # Old owner needs the lock to unlink.
            await replace_daemon(
                expected_pid=health.pid,
                presented=Presented(
                    expected, expected_policy_hash, identity_token(expected_policy)
                ),
            )
        else:
            return await _await_started(
                process, expected, binding, expected_policy, expected_policy_hash
            )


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
        logger.warning(
            {"operation": "diagnostic", "event": "update_not_followed", "reason": str(exc)}
        )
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
