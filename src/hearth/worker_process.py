"""Collect a local worker's output; cancellation ends and reaps the work we started."""

import asyncio
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import psutil

from hearth.cleanup import finish_cleanup
from hearth.config.child import child_context
from hearth.system.files import remove_tree
from hearth.system.processes import descendants

logger = logging.getLogger(__name__)


@contextmanager
def scratch_directory(root: Path) -> Iterator[Path]:
    """A new folder under `root`, removed on exit.

    A worker that was just killed can hold a file for a moment, and Windows refuses to
    delete what is open. Failing to remove the folder must not fail a read that finished.
    """
    path = Path(tempfile.mkdtemp(dir=root))
    try:
        yield path
    finally:
        try:
            remove_tree(path)
        except OSError as exc:
            logger.warning("Could not remove a scratch folder: %s", type(exc).__name__)


def _has_groups() -> bool:
    return sys.platform != "win32"


async def worker_output(
    *command: str, payload: bytes | None = None, own_group: bool = False
) -> tuple[int, bytes]:
    # Windows has no process groups to signal: the pipe path ends the worker's tree itself.
    if own_group and _has_groups():
        return await _group_output(command, payload)
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *command,
            **child_context(),
            stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    )
    reply: asyncio.Task[tuple[bytes, bytes]] | None = None
    try:
        process = await asyncio.shield(spawn)
        reply = asyncio.create_task(process.communicate(payload))
        output, _ = await asyncio.shield(reply)
        assert process.returncode is not None  # communicate waited for the child
        return process.returncode, output
    except BaseException:
        await finish_cleanup(_stop(spawn, reply, tree=own_group))
        raise


async def _stop(
    spawn: asyncio.Task[asyncio.subprocess.Process],
    reply: asyncio.Task[tuple[bytes, bytes]] | None,
    *,
    tree: bool = False,
) -> None:
    process = await spawn  # A caller can leave after fork but before the transport is ready.
    if process.returncode is None:
        # Taken first: once the worker is gone, nothing links its helpers to it.
        below = descendants(process.pid) if tree else ()
        with suppress(ProcessLookupError):
            process.kill()
        for helper in below:
            with suppress(psutil.Error):
                helper.kill()
    try:
        if reply is None:
            await process.communicate()
        else:
            await asyncio.gather(reply, return_exceptions=True)
    finally:
        await process.wait()


def _spawn_group(
    command: tuple[str, ...], fd: int, has_input: bool
) -> tuple[subprocess.Popen[bytes], int]:
    # asyncio's child watcher can reap in another thread before reporting the exit.
    # Do not register this Popen with it. Only our final wait can release the PID.
    process = subprocess.Popen(  # noqa: S603 - fixed local worker
        command,
        stdin=fd if has_input else subprocess.DEVNULL,
        stdout=fd,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        **child_context(),
    )
    group_id = process.pid  # setsid made this child the leader before exec succeeded
    return process, group_id


async def _group_output(command: tuple[str, ...], payload: bytes | None) -> tuple[int, bytes]:
    parent, child = socket.socketpair()
    with parent, child:
        spawn = asyncio.create_task(
            asyncio.to_thread(_spawn_group, command, child.fileno(), payload is not None)
        )
        try:
            process, _ = await asyncio.shield(spawn)
            child.close()
            loop = asyncio.get_running_loop()
            parent.setblocking(False)
            if payload is not None:
                await loop.sock_sendall(parent, payload)
                parent.shutdown(socket.SHUT_WR)
            output = bytearray()
            while chunk := await loop.sock_recv(parent, 64 * 1024):
                output.extend(chunk)
            # A helper may use its own pipes, so EOF does not mean the group is empty.
            # Observe exit without reaping: the leader still reserves its group ID.
            leader = psutil.Process(process.pid)
            while leader.status() != psutil.STATUS_ZOMBIE:  # noqa: ASYNC110 - non-reaping probe
                await asyncio.sleep(0.01)
        finally:
            await finish_cleanup(_stop_group(spawn))
        assert process.returncode is not None
        return process.returncode, bytes(output)


async def _stop_group(spawn: asyncio.Task[tuple[subprocess.Popen[bytes], int]]) -> None:
    if sys.platform == "win32":
        raise NotImplementedError("Windows has no process groups; worker_output kills the tree")
    process, group_id = await spawn  # Keep the worker socket valid through a cancelled launch.
    if process.returncode is None:
        try:
            with suppress(psutil.NoSuchProcess, ProcessLookupError):
                leader = psutil.Process(group_id)
                if leader.ppid() == os.getpid():
                    try:
                        os.killpg(group_id, signal.SIGKILL)
                    except PermissionError:
                        # Darwin returns EPERM when the group's only member is a zombie.
                        if not psutil.MACOS or leader.status() != psutil.STATUS_ZOMBIE:
                            raise
        finally:
            await asyncio.to_thread(process.wait)
