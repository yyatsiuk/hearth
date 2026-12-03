"""Collect a local worker's output; cancellation ends and reaps the work we started."""

import asyncio
import os
import signal
from contextlib import suppress


async def worker_output(
    *command: str, payload: bytes | None = None, own_group: bool = False
) -> tuple[int, bytes]:
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=own_group,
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
        # A client on the normal verifier path does not need the browser teardown module.
        from hearth.engine.browser import _finish_cleanup  # noqa: PLC0415

        await _finish_cleanup(_stop(spawn, reply, own_group))
        raise


async def _stop(
    spawn: asyncio.Task[asyncio.subprocess.Process],
    reply: asyncio.Task[tuple[bytes, bytes]] | None,
    own_group: bool,
) -> None:
    process = await spawn  # A caller can leave after fork but before the transport is ready.
    with suppress(ProcessLookupError):
        if own_group and (process.returncode is None or (reply is not None and not reply.done())):
            # A video helper can hold the pipe open even after its group leader exits.
            os.killpg(process.pid, signal.SIGKILL)
        elif process.returncode is None:
            process.kill()
    try:
        if reply is None:
            await process.communicate()
        else:
            # Keep draining a large, partially written reply while the worker exits.
            await asyncio.gather(reply, return_exceptions=True)
    finally:
        await process.wait()
