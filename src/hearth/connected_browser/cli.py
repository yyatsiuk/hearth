"""Install and inspect the user-selected connected browser."""

import asyncio
import os
from collections.abc import MutableMapping
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

if TYPE_CHECKING:
    from hearth.setup.config import ConfigFile

app = typer.Typer(
    no_args_is_help=True, help="Connect a Chrome profile for explicit signed-in reads."
)


async def _start_if_absent() -> None:
    from hearth.daemon.lifecycle import DaemonBusy, ensure_running, probe_health  # noqa: PLC0415

    # Replacing an older daemon closes its native port, including a read in flight.
    # Staging needs only a listener. Normal clients negotiate daemon versions on use.
    try:
        if await probe_health() is None:
            await ensure_running()
    except DaemonBusy:
        return


class Access(StrEnum):
    ON = "on"
    OFF = "off"


ChromeDirectory = Annotated[
    Path | None,
    typer.Option(
        help="Override automatic detection with the parent of Profile Path in chrome://version."
    ),
]


async def _disconnect_if_running() -> None:
    from hearth.daemon.client import ServiceClient  # noqa: PLC0415
    from hearth.daemon.lifecycle import probe_health  # noqa: PLC0415

    if await probe_health() is not None:
        async with ServiceClient() as client:
            await client.request("POST", "/v1/browser/disconnect")


def _access_config(config: "ConfigFile", *, enabled: bool) -> bytes:
    doc = config.toml()
    if "connected_any_site" not in doc:
        if not enabled:
            return config.original or b""
        doc["connected_any_site"] = {}
    mode = doc["connected_any_site"]
    if not isinstance(mode, MutableMapping):
        raise ValueError(f"Use a [connected_any_site] table in {config.path}.")
    if enabled or mode.get("enabled") is True:
        mode["enabled"] = enabled
    return doc.as_string().encode()


@app.command()
def access(state: Access, chrome_user_data_dir: ChromeDirectory = None) -> None:
    """Turn on signed-in access to unprotected sites in Chrome, or turn it off."""
    from hearth.config import Settings  # noqa: PLC0415
    from hearth.config.daemon_paths import paths  # noqa: PLC0415
    from hearth.connected_browser import lease  # noqa: PLC0415
    from hearth.connected_browser.install import install, uninstall  # noqa: PLC0415
    from hearth.setup.config import ConfigFile  # noqa: PLC0415
    from hearth.setup.files import setup_lock  # noqa: PLC0415
    from hearth.tools.service_errors import DaemonUnavailable, ServiceError  # noqa: PLC0415

    enabled = state is Access.ON
    if not enabled and chrome_user_data_dir is not None:
        raise typer.BadParameter("Supply the Chrome directory with access on.")
    layout = paths()
    extension = None
    agent_access = False
    try:
        if any(
            key.lower() in {"hearth_connected_any_site", "hearth_connected_any_site__enabled"}
            for key in os.environ
        ):
            raise ValueError("Unset the HEARTH_CONNECTED_ANY_SITE environment override first.")
        with setup_lock(layout.home.resolve()):
            config = ConfigFile.read(layout.home / "config.toml")
            updated = _access_config(config, enabled=enabled)
            if enabled:
                settings = Settings()  # Validate policy and existing settings before staging.
                agent_access = settings.connected_browser.allow_mcp or (
                    "allow_mcp" not in settings.connected_browser.model_fields_set
                )
                extension = install(layout, chrome_user_data_dir, any_site=True)
                config.write(updated)
                lease.set_cli_pause(False)
                asyncio.run(_start_if_absent())
            else:
                if config.original is not None:
                    config.write(updated)
                try:
                    uninstall(layout)
                finally:
                    asyncio.run(_disconnect_if_running())
    except (OSError, ValueError, ServiceError, DaemonUnavailable) as exc:
        raise typer.BadParameter(str(exc)) from None
    if extension is None:
        typer.echo("Chrome access is off. Remove Hearth in chrome://extensions to clean up.")
        return
    scope = ", including from local agents" if agent_access else ""
    typer.echo(
        f"Hearth can read unprotected sites as you{scope}.\n"
        "In your Chrome, open chrome://extensions and turn on Developer mode.\n"
        f"Click Load unpacked and select {extension} (or reload the existing Hearth card)."
    )


@app.command("install")
def install_browser(chrome_user_data_dir: ChromeDirectory = None) -> None:
    """Stage the extension and register its native host; then load it in Chrome."""
    from hearth.config import Settings  # noqa: PLC0415
    from hearth.config.daemon_paths import paths  # noqa: PLC0415
    from hearth.connected_browser.install import install  # noqa: PLC0415
    from hearth.connected_browser.status import MODES  # noqa: PLC0415

    try:
        extension = install(paths(), chrome_user_data_dir)
        asyncio.run(_start_if_absent())
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None
    steps = (
        "Any-site mode is enabled. Once loaded, Hearth connects automatically. "
        "Check hearth browser status."
        if Settings().connected_any_site.enabled
        else "In per-site mode, click Connect or enable Connect when Chrome starts "
        "and grant the sites you want Hearth to read."
    )
    typer.echo(
        f"Staged Hearth extension in {extension}\n"
        "First load: open chrome://extensions in the intended profile, enable Developer mode, "
        "click Load unpacked and choose the folder above.\n"
        "Upgrading from before self-update: restart Chrome, or click the reload arrow on the "
        "Hearth card in chrome://extensions. Do this once.\n"
        f"{MODES}\n"
        f"{steps}\n"
        "For a disconnected 1.1.0 extension, restart Chrome once after staging.\n"
        "Later installs: a connected profile finishes its read, reloads a changed build "
        "and reconnects automatically with its existing grants."
    )


@app.command()
def status() -> None:
    """Show connection state, the active access mode and automatic read limits."""
    from hearth.connected_browser.status import render  # noqa: PLC0415
    from hearth.daemon.one_shot import request_sync  # noqa: PLC0415

    typer.echo(render(request_sync("GET", "/v1/browser/status")))


@app.command()
def disconnect() -> None:
    """Disconnect the profile and cancel its current read."""
    from hearth.daemon.one_shot import request_sync  # noqa: PLC0415

    typer.echo(request_sync("POST", "/v1/browser/disconnect"))


@app.command("uninstall")
def uninstall_browser() -> None:
    """Remove the owned native host/assets; also remove the extension in Chrome."""
    from hearth.config.daemon_paths import paths  # noqa: PLC0415
    from hearth.connected_browser.install import uninstall  # noqa: PLC0415
    from hearth.daemon.one_shot import request_sync  # noqa: PLC0415

    request_sync("POST", "/v1/browser/disconnect")
    uninstall(paths())
    typer.echo("Native host removed. Remove the Hearth extension in chrome://extensions.")
