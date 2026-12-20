"""Commands for many pages, a site, releases and the docs library."""

from pathlib import Path
from typing import Annotated

import typer

from hearth.changes.target import (
    DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS,
)
from hearth.changes.target import (
    MAX_MAX_CHARS,
    MIN_MAX_CHARS,
)
from hearth.cli.common import (
    Fallback,
    GuardBrowser,
    NoFallback,
    _guard,
    _reply,
    app,
    library_app,
)


@app.command("batch-scrape")
def batch_scrape(  # noqa: PLR0913, PLR0917 - CLI options are the public interface
    urls: list[str],
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    overwrite: bool = False,
    fallback: Fallback = None,
    query: Annotated[
        str | None, typer.Option(help="Select passages or CSV/XLSX rows from each URL.")
    ] = None,
    max_chars_each: Annotated[
        int,
        typer.Option(
            "--max-chars-each",
            "--max-chars",
            min=1,
            max=30_000,
            help="Character budget per page (--max-chars is the same option)",
        ),
    ] = 8000,
    browser: GuardBrowser = "auto",
    fresh: Annotated[bool, typer.Option(help="Bypass the cache for every URL.")] = False,
) -> None:
    """Read several URLs, optionally replacing a previously indexed output run."""
    _reply(
        "batch_scrape",
        {
            "urls": urls,
            "out_dir": str(output) if output else None,
            "fallback": fallback,
            "query": query,
            "max_chars_each": max_chars_each,
            "fresh": fresh,
        },
        overwrite=overwrite,
        public_only=browser == "public",
    )


@app.command()
def changes(
    target: Annotated[
        str,
        typer.Argument(
            help="pypi:<name>, npm:<name>, github:<owner>/<repo>, a project URL, or python, "
            "node, go, rust, postgresql, kubernetes, php or ruby"
        ),
    ],
    since: Annotated[
        str | None,
        typer.Option(help="YYYY-MM-DD; without it, the current and previous release only"),
    ] = None,
    max_chars: Annotated[
        int | None,
        typer.Option(
            min=MIN_MAX_CHARS,
            max=MAX_MAX_CHARS,
            show_default=str(CHANGES_MAX_CHARS),
            help="Size of the whole reply",
        ),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    no_fallback: NoFallback = False,
    browser: GuardBrowser = "auto",
) -> None:
    """Releases since a date with their release notes, or a language's latest release."""
    _reply(
        "changes",
        {
            "target": target,
            "since": since,
            **({"max_chars": max_chars} if max_chars is not None else {}),
        },
        json_output=json_output,
        no_fallback=no_fallback,
        public_only=browser == "public",
    )


@app.command("map")
def site_map(
    url: str,
    search: str | None = None,
    limit: Annotated[int, typer.Option(min=1, max=50_000)] = 500,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    no_fallback: NoFallback = False,
    browser: GuardBrowser = "auto",
) -> None:
    """List URLs from a site's sitemaps and start page."""
    _reply(
        "map",
        {"url": url, "search": search, "limit": limit},
        json_output=json_output,
        no_fallback=no_fallback,
        public_only=browser == "public",
    )


@app.command()
def crawl(  # noqa: PLR0913, PLR0917 - CLI flags
    url: str,
    output: Annotated[Path, typer.Option("-o", "--output")],
    limit: Annotated[int, typer.Option(min=1, max=500)] = 25,
    depth: Annotated[int, typer.Option(min=0, max=10)] = 2,
    include: Annotated[
        list[str] | None,
        typer.Option(help="Path glob to follow (default: the start URL's folder; '/*': the site)"),
    ] = None,
    exclude: Annotated[list[str] | None, typer.Option(help="Path glob not to follow")] = None,
    overwrite: bool = False,
    no_fallback: NoFallback = False,
    browser: GuardBrowser = "auto",
) -> None:
    """Write a robots-aware crawl of the start URL's folder and its index to a directory."""
    _reply(
        "crawl",
        {
            "url": url,
            "out_dir": str(output),
            "limit": limit,
            "max_depth": depth,
            "include": include,
            "exclude": exclude,
        },
        overwrite=overwrite,
        no_fallback=no_fallback,
        public_only=browser == "public",
    )


@library_app.command("add")
def library_add(
    url: str,
    limit: Annotated[int | None, typer.Option(min=1, max=500)] = None,
    depth: Annotated[int | None, typer.Option(min=0, max=10)] = None,
) -> None:
    """Mirror the docs subtree at URL (its folder and below) into the library."""
    _reply("cli_library_add", {"url": url, "limit": limit, "depth": depth})


@library_app.command("refresh")
def library_refresh(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """Re-crawl every mirror, or the one named by host, host/name or root URL."""
    _reply("cli_library_refresh", {"name": name})


@library_app.command("sync")
def library_sync(
    project: Annotated[Path, typer.Option(help="Project folder with lockfiles")] = Path(),
    limit: Annotated[int, typer.Option(min=1, max=500)] = 100,
    depth: Annotated[int, typer.Option(min=0, max=10)] = 2,
    dry_run: bool = False,
) -> None:
    """Mirror docs for the project's direct dependencies at their locked versions."""
    _reply(
        "cli_library_sync",
        {"project": str(project), "limit": limit, "depth": depth, "dry_run": dry_run},
    )


@library_app.command("search")
def library_search(
    query: str,
    site: Annotated[str | None, typer.Option(help="Limit to one host")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=50)] = 10,
) -> None:
    """Ranked sections with file paths and line ranges; read only those lines."""
    _reply("library_search", {"query": query, "site": site, "limit": limit})


@library_app.command("list")
def library_list() -> None:
    """Mirrors with their root URLs, pages and size, and the library's budget."""
    _reply("library_list", {})


@library_app.command("remove")
def library_remove(name: str) -> None:
    """Delete a mirror by host, host/name or root URL."""
    from hearth.config import Settings, paths  # noqa: PLC0415
    from hearth.library import maintain, render_mirrors  # noqa: PLC0415
    from hearth.library.layout import remove as remove_mirror  # noqa: PLC0415

    settings = _guard(Settings).library
    removed = _guard(lambda: remove_mirror(paths().library, name))
    if not removed:
        raise typer.BadParameter(f"No mirror matches {name!r}; see `hearth library list`.")
    live = _guard(lambda: maintain(paths().library, settings))
    typer.echo(
        f"Removed {len(removed)} generation(s).\n"
        + render_mirrors(live, paths().library, settings.max_bytes)
    )


@library_app.command("path")
def library_path() -> None:
    """Print the library folder, for agents and scripts."""
    from hearth.config import paths  # noqa: PLC0415

    typer.echo(str(paths().library))


@app.command("crawl-status")
def crawl_status(job_id: str) -> None:
    """Show a crawl job that outlived the initial command."""
    _reply("crawl_status", {"job_id": job_id})
