"""A daemon that outlived its macOS login session is replaced by the next client."""

import asyncio
import os
import signal
import sys

import httpx
import psutil
import pytest

from hearth.daemon.lifecycle import ensure_running, probe_health, stop_daemon
from hearth.daemon.sockets import paths
from tests.support import ended_session

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(sys.platform != "darwin", reason="macOS login sessions"),
]


async def _answering(process: asyncio.subprocess.Process) -> None:
    for _ in range(300):
        if process.returncode is not None:
            pytest.fail(f"the daemon exited with {process.returncode} before answering")
        health = await probe_health()
        if health is not None and health.pid == process.pid:
            return
        await asyncio.sleep(0.05)
    pytest.fail("the daemon did not answer within 15 s")


async def _reports_ended_session() -> bool:
    # Written out rather than imported, so that this test also runs on code without the check.
    transport = httpx.AsyncHTTPTransport(uds=str(paths().socket))
    async with httpx.AsyncClient(transport=transport, base_url="http://hearth") as client:
        for _ in range(100):
            response = await client.get("/v1/health")
            if response.headers.get("X-Hearth-Login-Session") == "ended":
                return True
            await asyncio.sleep(0.1)
    return False


async def test_a_daemon_that_outlived_its_login_session_is_replaced() -> None:
    # 2026-12-08: after a login-session restart every Chrome launch of the surviving daemon
    # failed with kLSNoExecutableErr until a person replaced the daemon.
    if not ended_session.in_live_gui_session():
        pytest.skip("this test process is not in a live GUI login session")
    old = await asyncio.create_subprocess_exec(
        *ended_session.daemon_command(os.environ["HEARTH_HOME"]),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    replacement: psutil.Process | None = None
    try:
        await _answering(old)
        old.send_signal(signal.SIGUSR1)
        reported = await _reports_ended_session()
        health = await ensure_running()
        replacement = psutil.Process(health.pid)
        assert health.pid != old.pid
        assert reported
        # It stopped cleanly for the replacement, as it does for an update.
        assert await asyncio.wait_for(old.wait(), 60) == 0
    finally:
        await stop_daemon()
        if replacement is not None:
            await asyncio.to_thread(replacement.wait, 30)
        if old.returncode is None:
            old.kill()
            await old.wait()
