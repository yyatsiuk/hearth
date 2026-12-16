"""Even a failed engine teardown cannot acknowledge stop with Chrome still running."""

import asyncio
import os
from pathlib import Path

import pytest

from hearth.config.daemon_paths import paths
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import probe_health, stop_daemon
from hearth.daemon.processes import profile_owner, terminate, under_roots
from hearth.system.spawn import python_environment, python_executable
from hearth.tools.requests import ScrapeRequest

pytestmark = pytest.mark.browser

# Exercise the normal daemon and read path. Only its close callback is fault-injected.
_FAULT = """
import sys
if sys.orig_argv[1:3] == ["-m", "hearth.daemon"]:
    from hearth.daemon.app import Service
    from hearth.config.daemon_paths import paths
    async def broken(self):
        (paths().home / "close-failed").touch()
        raise RuntimeError('fixture: service close failed before closing its browser')
    Service.close = broken
"""


async def test_stop_waits_for_chrome_after_broken_close(
    fixture_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The child must use the same short socket as this client.
    monkeypatch.setenv("HEARTH_HOME", os.environ["TMPDIR"] + "/stop")
    home = paths().home.resolve()
    # Preserve the real daemon argv so the run guard can find it on a runner timeout.
    (tmp_path / "sitecustomize.py").write_text(_FAULT, encoding="utf-8")
    search_path = os.pathsep.join(filter(None, (str(tmp_path), os.getenv("PYTHONPATH"))))
    daemon = await asyncio.create_subprocess_exec(
        python_executable(),
        "-m",
        "hearth.daemon",
        "--home",
        str(home),
        env={**os.environ, **python_environment(), "PYTHONPATH": search_path},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    browsers = []
    try:
        async with asyncio.timeout(15):
            while await probe_health() is None:
                assert daemon.returncode is None
                await asyncio.sleep(0.05)
        async with ServiceClient() as client:
            doc = await client.scrape(
                ScrapeRequest(cwd=str(Path.cwd()), url=fixture_server + "/spa")
            )
        assert doc.ok
        browsers = [
            item
            for item in await asyncio.to_thread(under_roots, (home,))
            if item.kind == "Chrome" and profile_owner(item.directory) == daemon.pid
        ]
        assert browsers, "the read must really start a daemon-owned Chrome"
        assert await stop_daemon()
        assert (home / "close-failed").is_file()
        assert not any(item.process.is_running() for item in browsers)
    finally:
        if daemon.returncode is None:
            try:
                await asyncio.wait_for(daemon.wait(), 2)
            except TimeoutError:
                daemon.kill()
                await daemon.wait()
        await asyncio.to_thread(terminate, browsers)
