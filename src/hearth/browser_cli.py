"""Explicit local setup; reading through the browser is always opt-in per scrape."""

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.status import render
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
    typer.echo(
        f"Staged Hearth extension in {extension}\n"
        "First load: open chrome://extensions in the intended profile, enable Developer mode, "
        "click Load unpacked and choose the folder above.\n"
        "Upgrading from before self-update: restart Chrome, or click the reload arrow on the "
        "Hearth card in chrome://extensions. Do this once.\n"
        "With [connected_startup] enabled = true or Connect when Chrome starts selected, "
        "the profile connects automatically. Otherwise click Connect in the popup. "
        "Click Allow for each new site and approve Chrome's request if prompted.\n"
        "For disconnected version 1.1.0, click Connect once or restart Chrome to load keepalive.\n"
        "Later installs: a connected profile finishes its read, reloads a changed build "
        "and reconnects automatically with its existing grants."
    )


@app.command()
def status() -> None:
    """Show connection state and exact site grants, without opening a page."""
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
