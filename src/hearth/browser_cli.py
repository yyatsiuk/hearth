"""Explicit local setup; reading through the browser is always opt-in per scrape."""

from pathlib import Path
from typing import Annotated

import typer

from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.status import render
from hearth.daemon.client import request_sync
from hearth.daemon.paths import paths

app = typer.Typer(
    no_args_is_help=True, help="Connect a Chrome profile for explicit signed-in reads."
)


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
        request_sync("GET", "/v1/health")
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(
        "1. Open chrome://extensions in the Chrome profile you want to connect.\n"
        "2. Turn on Developer mode. Click Load unpacked and choose this folder:\n"
        f"   {extension}\n"
        "   If Hearth is already loaded from this folder, click Reload on its card.\n"
        "3. Open Chrome's Extensions menu, click Hearth connected reader, then Connect.\n"
        "4. Click Allow beside your site, or enter its origin and click Add site. "
        "Approve Chrome's request if prompted."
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
