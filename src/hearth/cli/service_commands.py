"""Commands for the service and its diagnostics: mcp, daemon, setup, doctor, cache, eval."""

import asyncio
import importlib
import sys
from collections import deque
from typing import Annotated, Literal, cast

import typer

from hearth.cli.common import _guard, app, cache_app, daemon_app, recovery_app
from hearth.tools.sets import ToolSet
from hearth.unlock.cli import register as register_unlock


@app.command()
def mcp(
    tools: Annotated[
        ToolSet | None,
        typer.Option(help="core, small, research, or all (every tool). Default: mcp.tools (core)."),
    ] = None,
) -> None:
    """Run the stdio MCP server."""
    from hearth.mcp.server import main  # noqa: PLC0415 - keep ordinary CLI startup small

    main(tools)


@daemon_app.command("start")
def daemon_start() -> None:
    from hearth.daemon.lifecycle import ensure_running  # noqa: PLC0415

    health = _guard(lambda: asyncio.run(ensure_running()))
    typer.echo(
        f"Daemon running: PID {health.pid}, version {health.version}, build {health.build_id}"
        if health
        else "Daemon is reachable; health response is busy."
    )


@daemon_app.command("stop")
def daemon_stop() -> None:
    from hearth.daemon.lifecycle import stop_daemon  # noqa: PLC0415

    stopped = _guard(lambda: asyncio.run(stop_daemon()))
    typer.echo("Daemon stopped." if stopped else "Daemon is not running.")


@daemon_app.command("status")
def daemon_status() -> None:
    from hearth.daemon import lifecycle  # noqa: PLC0415

    health = _guard(lambda: asyncio.run(lifecycle.daemon_status()))
    if health is None:
        typer.echo("Daemon is not running.")
        raise typer.Exit(1)
    typer.echo(health.model_dump_json(indent=2))


@daemon_app.command("logs")
def daemon_logs(lines: Annotated[int, typer.Option(min=1)] = 20) -> None:
    from hearth.config import paths  # noqa: PLC0415

    def tail() -> str:
        if not paths().log_file.exists():
            return "No daemon logs yet."
        with paths().log_file.open(encoding="utf-8") as stream:
            return "".join(deque(stream, maxlen=lines)).rstrip()

    typer.echo(_guard(tail))


@app.command()
def setup(
    dry_run: Annotated[bool, typer.Option(help="Print the plan without making changes.")] = False,
    quick: Annotated[bool, typer.Option(help="Skip the live search query.")] = False,
    no_search: Annotated[
        bool, typer.Option("--no-search", help="Skip search setup and checks.")
    ] = False,
    register: Annotated[
        bool, typer.Option(help="Only offer to register installed agent clients.")
    ] = False,
    from_store: Annotated[
        bool,
        typer.Option("--from-store", help="Then connect the extension from the Chrome Web Store."),
    ] = False,
) -> None:
    """Set up the reader and optional web search, then offer to connect agents."""
    from hearth.setup.from_uvx import install_and_continue, runs_from_cache  # noqa: PLC0415
    from hearth.setup.plan import run_setup  # noqa: PLC0415

    def run() -> int:
        try:
            if runs_from_cache() and not dry_run:
                given = sys.argv[sys.argv.index("setup") + 1 :]
                return install_and_continue(given, typer.echo)
            return run_setup(
                dry_run=dry_run,
                quick=quick,
                register=register,
                no_search=no_search,
                from_store=from_store,
                emit=typer.echo,
            )
        except OSError as exc:
            raise ValueError(
                f"{exc}. Check HEARTH_HOME paths and write permissions, then retry."
            ) from exc

    raise typer.Exit(_guard(run))


@app.command()
def doctor(
    quick: Annotated[
        bool, typer.Option(help="Check the engine list without sending queries.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option(help="Show full diagnostics and test each engine.")
    ] = False,
) -> None:
    """Show what works and how to fix missing setup."""

    from hearth.setup.doctor import diagnose, render_doctor  # noqa: PLC0415

    report = _guard(lambda: asyncio.run(diagnose(quick=quick, exhaustive=verbose)))
    typer.echo(render_doctor(report, compact=not verbose))
    raise typer.Exit(report.exit_code)


@app.command()
def stats(
    days: Annotated[int, typer.Option(min=1)] = 7,
    hosts: Annotated[
        int,
        typer.Option(
            min=0, help="Hosts with a failed or refused read to list; 0 lists every host."
        ),
    ] = 15,
) -> None:
    """Summarise recent requests from the rotated daemon logs."""
    from hearth.daemon.running_stats import page_core  # noqa: PLC0415
    from hearth.daemon.stats import UsageStats, collect_stats  # noqa: PLC0415
    from hearth.daemon.stats_report import render_stats  # noqa: PLC0415

    async def usage() -> UsageStats:
        logged = await collect_stats(days=days)
        return logged.model_copy(update={"page_core": await page_core()})

    typer.echo(_guard(lambda: render_stats(asyncio.run(usage()), hosts=hosts)))


@app.command()
def reads(
    by: Literal["site", "day", "hour", "tool", "client"] = "site",
    site: Annotated[str | None, typer.Option(help="Match the exact requested host.")] = None,
    since: Annotated[
        str | None, typer.Option(help="First UTC date, inclusive (YYYY-MM-DD).")
    ] = None,
    until: Annotated[
        str | None, typer.Option(help="Last UTC date, inclusive (YYYY-MM-DD).")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print groups as JSON lines.")
    ] = False,
    raw: Annotated[
        bool, typer.Option("--raw", help="Print individual records as JSON lines.")
    ] = False,
) -> None:
    """Show the sites, times and clients recorded by the local read journal."""
    from hearth.config import paths  # noqa: PLC0415
    from hearth.reading.report import report_lines  # noqa: PLC0415

    def show() -> None:
        for line in report_lines(
            paths().log_file.parent,
            by=by,
            site=site,
            since=since,
            until=until,
            json_output=json_output,
            raw=raw,
        ):
            typer.echo(line)

    _guard(show)


@cache_app.command("stats")
def cache_stats() -> None:
    from hearth.cache.store import SQLiteCache  # noqa: PLC0415

    typer.echo(_guard(lambda: asyncio.run(SQLiteCache().stats())))


@cache_app.command("clear")
def cache_clear() -> None:
    from hearth.cache.store import SQLiteCache  # noqa: PLC0415

    _guard(lambda: asyncio.run(SQLiteCache().clear()))
    typer.echo("Cache cleared.")


@recovery_app.command("reset")
def recovery_reset() -> None:
    """Delete idle recovery profiles; active readers keep their state until they finish."""
    from hearth.engine.challenge.browser import reset_profiles  # noqa: PLC0415

    deleted, busy = _guard(lambda: asyncio.run(reset_profiles()))
    typer.echo(f"Recovery profiles deleted: {deleted}; busy: {busy}.")


register_unlock(app, _guard)


@app.command(
    "eval",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
)
def eval_command(context: typer.Context) -> None:
    """Run the eval kit (capture, run, baseline, compare)."""
    try:
        module = importlib.import_module("hearth.evalkit.cli")
    except ModuleNotFoundError as exc:
        if exc.name not in ("hearth.evalkit", "hearth.evalkit.cli"):
            raise
        typer.echo("The eval kit is not installed in this environment.")
        raise typer.Exit(1) from None
    eval_app = cast(typer.Typer, module.eval_app)
    eval_app(args=context.args, prog_name="hearth eval")
