"""Turn reads through the person's own Chrome on or off, for the command and for setup."""

import asyncio
import os
import sys
from collections.abc import Callable, Coroutine, MutableMapping
from pathlib import Path

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.connected_browser import lease
from hearth.connected_browser.install import (
    install,
    registered_directory,
    stage_path,
    uninstall,
)
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import DaemonBusy, ensure_running, probe_health
from hearth.setup.config import ConfigFile
from hearth.setup.files import setup_lock


async def start_if_absent() -> None:
    # Replacing an older daemon closes its native port, including a read in flight.
    # Staging needs only a listener. Normal clients negotiate daemon versions on use.
    try:
        if await probe_health() is None:
            await ensure_running()
    except DaemonBusy:
        return


async def disconnect_if_running() -> None:
    if await probe_health() is not None:
        async with ServiceClient() as client:
            await client.request("POST", "/v1/browser/disconnect")


def _access_config(config: ConfigFile, *, enabled: bool) -> bytes:
    doc = config.toml()
    if "connected_any_site" not in doc:
        doc["connected_any_site"] = {}
    mode = doc["connected_any_site"]
    if not isinstance(mode, MutableMapping):
        raise ValueError(f"Use a [connected_any_site] table in {config.path}.")
    # A written "off" is the person's decision: replies stop offering this (offer.py).
    mode["enabled"] = enabled
    return doc.as_string().encode()


def _folder_step() -> str:
    """The folder is inside a hidden directory, which a file dialog does not show."""
    if sys.platform == "darwin":
        return "   (It is a hidden folder: press Cmd+Shift+G in the dialog and paste it.)"
    return "   (It is a hidden folder: press Ctrl+L in the dialog and paste it.)"


def turn_on(
    chrome_user_data_dir: Path | None = None,
    *,
    start: Callable[[], Coroutine[None, None, None]] | None = None,
) -> str:
    """Let hearth read unprotected sites through the person's Chrome; the clicks still to do.

    Only a person's command or answer calls this: `hearth browser access on` and the question
    of `hearth setup`. No tool of an agent does.
    """

    _refuse_override()
    layout = paths()
    with setup_lock(layout.home.resolve()):
        config = ConfigFile.read(layout.home / "config.toml")
        updated = _access_config(config, enabled=True)
        settings = Settings()  # Validate policy and existing settings before staging.
        agents = settings.connected_browser.allow_mcp or (
            "allow_mcp" not in settings.connected_browser.model_fields_set
        )
        extension = install(layout, chrome_user_data_dir, any_site=True)
        config.write(updated)
        lease.set_cli_pause(False)
        asyncio.run((start or start_if_absent)())
    scope = ", including from local agents" if agents else ""
    return (
        f"Hearth can read unprotected sites as you{scope}, once its extension is in Chrome:\n"
        "1. In your Chrome, open chrome://extensions and turn on Developer mode (top right).\n"
        "2. Click Load unpacked and choose this folder:\n"
        f"   {extension}\n"
        f"{_folder_step()}\n"
        "Is there a Hearth card already? Click its reload arrow instead.\n"
        f"Set up for the Chrome whose data is in {registered_directory(stage_path(layout))}. "
        "For another one, add --chrome-user-data-dir.\n"
        "To check, run hearth browser status. To undo, run hearth browser access off."
    )


def _refuse_override() -> None:
    if any(
        key.lower() in {"hearth_connected_any_site", "hearth_connected_any_site__enabled"}
        for key in os.environ
    ):
        raise ValueError("Unset the HEARTH_CONNECTED_ANY_SITE environment override first.")


def turn_off(*, disconnect: Callable[[], Coroutine[None, None, None]] | None = None) -> None:
    """Undo `turn_on`, and record the decision."""

    _refuse_override()
    layout = paths()
    with setup_lock(layout.home.resolve()):
        config = ConfigFile.read(layout.home / "config.toml")
        config.write(_access_config(config, enabled=False))
        try:
            uninstall(layout)
        finally:
            asyncio.run((disconnect or disconnect_if_running)())
