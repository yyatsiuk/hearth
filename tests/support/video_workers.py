"""Child process fixtures for video worker cancellation and group ownership tests."""

import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import pytest


def stub_watcher(
    monkeypatch: pytest.MonkeyPatch, started: asyncio.Event, killed: asyncio.Event
) -> None:
    async def communicate(_input: bytes) -> tuple[bytes, None]:
        started.set()
        await killed.wait()
        return b"", None

    # ThreadedChildWatcher already did waitpid, but its event-loop callback has not
    # set Process.returncode. An async transport with this PID has lost ownership.
    watched = Mock(returncode=None, pid=17, communicate=communicate, wait=AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=watched))


def fixture_command(port: int, *, crash: bool) -> tuple[str, ...]:
    # Let the leader exit only once the test knows which real fixture group it owns.
    helper = (
        "import os, socket, sys\n"
        "with socket.create_connection(('127.0.0.1', int(sys.argv[2]))) as s:\n"
        "    s.sendall(os.getpgrp().to_bytes(8, 'big'))\n"
        "    if s.recv(1):\n"
        "        os.write(int(sys.argv[1]), b'x')\n"
        "        s.recv(1)\n"
    )
    leader = (
        "import os, subprocess, sys\n"
        "r, w = os.pipe()\n"
        "stdio = {}\n"
        "if sys.argv[3] == '9':\n"
        "    stdio = dict.fromkeys(('stdin', 'stdout', 'stderr'), subprocess.DEVNULL)\n"
        "args = [sys.executable, '-c', sys.argv[1], str(w), sys.argv[2]]\n"
        "subprocess.Popen(args, pass_fds=(w,), **stdio)\n"
        "os.close(w)\n"
        "os.read(r, 1)\n"
        "os._exit(int(sys.argv[3]))"
    )
    return sys.executable, "-c", leader, helper, str(port), "9" if crash else "0"
