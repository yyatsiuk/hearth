"""Install and inspect the owner-selected connected browser."""

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from hearth.config import Settings
from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.status import MODES, render
from hearth.daemon.client import request_sync
from hearth.daemon.lifecycle import DaemonBusy, ensure_running, probe_health
from hearth.daemon.paths import paths

app = typer.Typer(
    no_args_is_help=True, help="Connect a Chrome profile for explicit signed-in reads."
)


async def _start_if_absent() -> None:
    # Replacing an older daemon closes its native port, including a read in flight.
    # Staging needs only a listener. Normal clients negotiate daemon versions on use.
    try:
        if await probe_health() is None:
            await ensure_running()
    except DaemonBusy:
        return


@app.command("install")
def install_browser(
    chrome_user_data_dir: Annotated[
        Path | None,
        typer.Option(
            help="Override automatic detection with the parent of Profile Path in chrome://version."
        ),
    ] = None,
) -> None:
    """Stage the extension and register its native host; then load it in Chrome."""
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
    typer.echo(render(request_sync("GET", "/v1/browser/status")))


@app.command()
def disconnect() -> None:
    """Disconnect the profile and cancel its current read."""
    typer.echo(request_sync("POST", "/v1/browser/disconnect"))


@app.command("uninstall")
def uninstall_browser() -> None:
    """Remove the owned native host/assets; also remove the extension in Chrome."""
    request_sync("POST", "/v1/browser/disconnect")
    uninstall(paths())
    typer.echo("Native host removed. Remove the Hearth extension in chrome://extensions.")
