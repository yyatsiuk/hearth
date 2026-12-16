"""The Typer objects every command registers on, the error boundary and the wire call."""

import asyncio
import sqlite3
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import ValidationError

from hearth import __version__, registry
from hearth.config.policy_files import PolicyError
from hearth.connected_browser.cli import app as browser_app
from hearth.tools.reply import ReplyCall
from hearth.tools.service_errors import DaemonUnavailable, ServiceError


def use_utf8_streams(streams: Sequence[Any] | None = None) -> None:
    """Write UTF-8 and `\\n` to stdout and stderr on Windows.

    Python there encodes a pipe or a file with the ANSI code page, which raises
    `UnicodeEncodeError` on most text from the world's pages, and ends lines with `\\r\\n`.
    """
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr) if streams is None else streams:
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")


class _Entry(typer.Typer):
    """The `hearth` command: the console script calls the app, which fixes the streams first."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        use_utf8_streams()
        return super().__call__(*args, **kwargs)


app = _Entry(
    no_args_is_help=True, help="Read public pages, search, map and crawl through a local daemon."
)
daemon_app = typer.Typer(no_args_is_help=True)
cache_app = typer.Typer(no_args_is_help=True)
recovery_app = typer.Typer(no_args_is_help=True)
library_app = typer.Typer(
    no_args_is_help=True, help="Docs mirrored as local Markdown files that agents search first."
)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"hearth {__version__}")
        raise typer.Exit


@app.callback()
def _options(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Show the installed version and exit.",
        ),
    ] = False,
) -> None:
    """Read public pages, search, map and crawl through a local daemon."""


app.add_typer(daemon_app, name="daemon")
app.add_typer(library_app, name="library")
app.add_typer(cache_app, name="cache")
app.add_typer(browser_app, name="browser")
app.add_typer(recovery_app, name="recovery")
# The priced-offer kinds' commands and group, when they are installed (hearth/registry.py).
for added_group in registry.loaded().groups:
    app.add_typer(added_group.app, name=added_group.name)
for added in registry.loaded().commands:
    app.command(added.name, hidden=added.hidden, help=added.help)(added.callback)


def _guard[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except PolicyError as exc:
        detail = " ".join(str(exc).split())
        typer.echo(
            f"Hearth: {detail}. Fix the policy file or HEARTH_POLICY_FILE, then retry.", err=True
        )
        raise typer.Exit(2) from None
    except (
        DaemonUnavailable,
        ServiceError,
        ValidationError,
        ValueError,
        OSError,
        sqlite3.OperationalError,
    ) as exc:
        typer.echo(f"Hearth: {exc}", err=True)
        raise typer.Exit(1) from None


def _reply(
    name: str,
    arguments: dict[str, Any],
    *,
    json_output: bool = False,
    overwrite: bool = False,
    no_fallback: bool = False,
    public_only: bool = False,
    allow_local: bool = False,
) -> None:
    call = ReplyCall(
        cwd=str(Path.cwd()),
        arguments=arguments,
        source="cli",
        json_output=json_output,
        overwrite=overwrite,
        no_fallback=no_fallback,
        public_only=public_only,
        allow_local=allow_local,
    )
    from hearth.daemon.one_shot import reply_once  # noqa: PLC0415 - first wire request

    reply = _guard(lambda: asyncio.run(reply_once(name, call)))
    if reply.tool_error:
        typer.echo(f"Hearth: {reply.text}", err=True)
        raise typer.Exit(1)
    typer.echo(reply.text)
    if reply.failed:
        raise typer.Exit(1)


# None keeps the config's [fallback.firecrawl] enabled setting.
Fallback = Annotated[
    bool | None,
    typer.Option(
        "--fallback/--no-fallback",
        help="Allow or refuse a paid Firecrawl read of a blocked page (default: config)",
    ),
]
# These commands may restrict an existing reader. Only single-page scrape can
# explicitly start a read in the connected browser.
GuardBrowser = Annotated[
    Literal["auto", "public"],
    typer.Option(help="Use public to exclude the user's browser. Auto keeps the usual reader."),
]
NoFallback = Annotated[bool, typer.Option("--no-fallback", help="Never use the paid fallback.")]
