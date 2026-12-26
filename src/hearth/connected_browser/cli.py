"""Install and inspect the user-selected connected browser."""

import asyncio
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(
    no_args_is_help=True, help="Connect a Chrome profile for explicit signed-in reads."
)


async def _start_if_absent() -> None:
    from hearth.setup.chrome_access import start_if_absent  # noqa: PLC0415

    await start_if_absent()


async def _disconnect_if_running() -> None:
    from hearth.setup.chrome_access import disconnect_if_running  # noqa: PLC0415

    await disconnect_if_running()


class Access(StrEnum):
    ON = "on"
    OFF = "off"


ChromeDirectory = Annotated[
    Path | None,
    typer.Option(
        help="Override automatic detection with the parent of Profile Path in chrome://version."
    ),
]


@app.command()
def access(
    state: Access,
    chrome_user_data_dir: ChromeDirectory = None,
    from_store: Annotated[
        bool,
        typer.Option("--from-store", help="Chrome has the extension from the Chrome Web Store."),
    ] = False,
) -> None:
    """Turn on signed-in access to unprotected sites in Chrome, or turn it off."""
    from hearth.setup.chrome_access import turn_off, turn_on_guided  # noqa: PLC0415
    from hearth.tools.service_errors import DaemonUnavailable, ServiceError  # noqa: PLC0415

    if state is Access.OFF and (chrome_user_data_dir is not None or from_store):
        raise typer.BadParameter("--chrome-user-data-dir and --from-store go with access on.")
    try:
        if state is Access.ON:
            turn_on_guided(
                typer.echo, chrome_user_data_dir, start=_start_if_absent, from_store=from_store
            )
            return
        turn_off(disconnect=_disconnect_if_running)
    except (OSError, ValueError, ServiceError, DaemonUnavailable) as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(
        "Chrome access is off, and replies no longer suggest it. "
        "Remove Hearth in chrome://extensions to clean up."
    )


def _guided(extension: Path) -> bool:
    """Show a person at a terminal the way in any-site mode, as `access on` does."""
    from hearth.config.daemon_paths import paths  # noqa: PLC0415
    from hearth.connected_browser.install import registered_directory, stage_path  # noqa: PLC0415
    from hearth.setup.extension_load import at_terminal, guide  # noqa: PLC0415

    directory = registered_directory(stage_path(paths()))
    if not at_terminal() or directory is None:
        return False
    guide(extension, directory, emit=typer.echo)
    return True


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
    if Settings().connected_any_site.enabled and _guided(extension):
        return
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
