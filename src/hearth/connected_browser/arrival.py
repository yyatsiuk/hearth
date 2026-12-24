"""The seconds after a start in which the person's Chrome is still on its way back.

Its extension reconnects by itself after every start of the daemon, but not at once: the native
host looks for the daemon at intervals. A page refused in that gap was answered as if Chrome had
never been set up (7 of 90 shop and refusing questions of benchmark 3, 2026-12-14).
"""

import asyncio
import time
from collections.abc import Callable

import psutil

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import installation_state, stage_path
from hearth.connected_browser.lease import cli_paused
from hearth.connected_browser.presence import chrome_instance, observation

# Twice the native host's longest pause (native.py) and room for its handshake.
ARRIVES_S = 10.0
_LOOK_S = 0.1


def _expected(settings: Settings) -> bool:
    """Chrome runs, holds the extension and connects without a click."""
    if not (
        settings.connected_any_site.enabled
        or settings.connected_startup.enabled
        or settings.connected_keepalive.enabled
    ):
        return False
    layout = paths()
    stage = stage_path(layout)
    if installation_state(layout) != "staged" or cli_paused():
        return False
    instance = chrome_instance(stage)
    return bool(instance) and observation(stage, instance) != "paused"


def _since_start() -> float:
    """Seconds since this daemon started, whenever this module was first used."""
    return time.time() - psutil.Process().create_time()


async def wait_for_chrome(ready: Callable[[], bool], settings: Settings, ends: float) -> bool:
    """Whether Chrome is ready, waiting for it only just after a start and never past `ends`."""
    if ready():
        return True
    now = asyncio.get_running_loop().time
    ends = min(ends, now() + ARRIVES_S - _since_start())
    if now() >= ends or not await asyncio.to_thread(_expected, settings):
        return False
    while not ready():
        if now() >= ends:
            return False
        await asyncio.sleep(_LOOK_S)
    return True
