"""Command-line facade for the local service and its diagnostics."""

import asyncio
import importlib
import sqlite3
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, cast
from urllib.parse import unquote, urlsplit

import typer
from pydantic import TypeAdapter, ValidationError

from hearth.availability import CarClass, Kind, Lookup, Order, read_lookup, render_lookup
from hearth.browser_cli import app as browser_app
from hearth.cache import SQLiteCache
from hearth.changes.models import ChangesReport
from hearth.changes.target import (
    DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS,
)
from hearth.changes.target import (
    MAX_MAX_CHARS,
    MIN_MAX_CHARS,
    parse_since,
    parse_target,
)
from hearth.cli_unlock import register as register_unlock
from hearth.config import Settings, paths
from hearth.daemon.client import ServiceClient, ServiceError, request_sync
from hearth.daemon.lifecycle import DaemonUnavailable, ensure_running, probe_health, stop_daemon
from hearth.daemon.schemas import (
    BatchRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
)
from hearth.document_output import validate_offset
from hearth.library import LibraryIndex, maintain, render_hits, render_mirrors
from hearth.library.layout import remove as remove_mirror
from hearth.library.requests import add_request
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    CrawlReport,
    CrawlResult,
    DocStats,
    Document,
    MapReport,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    TimeRange,
)
from hearth.output import (
    CRAWL_INLINE,
    MAP_INLINE,
    allowed_roots,
    render_batch,
    render_batch_search,
    render_crawl,
    render_crawl_report,
    render_document,
    render_map,
    render_outline_document,
    render_search,
    save_map,
    save_section,
)
from hearth.policy_files import PolicyError
from hearth.tool_sets import ToolSet

app = typer.Typer(
    no_args_is_help=True, help="Read public pages, search, map and crawl through a local daemon."
)
daemon_app = typer.Typer(no_args_is_help=True)
cache_app = typer.Typer(no_args_is_help=True)
recovery_app = typer.Typer(no_args_is_help=True)
library_app = typer.Typer(
    no_args_is_help=True, help="Docs mirrored as local Markdown files that agents search first."
)
app.add_typer(daemon_app, name="daemon")
app.add_typer(library_app, name="library")
app.add_typer(cache_app, name="cache")
app.add_typer(browser_app, name="browser")
app.add_typer(recovery_app, name="recovery")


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


def _local_document(url: str) -> Document:
    parsed = urlsplit(url)
    if parsed.netloc not in ("", "localhost"):
        raise ValueError("Remote file authorities are not allowed")
    path = Path(unquote(parsed.path)).resolve(strict=True)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeError:
        return Document(
            url=url,
            final_url=path.as_uri(),
            status="unsupported",
            saved_path=str(path),
            error="Local file is not UTF-8 text",
            fetched_at=datetime.now(UTC),
            tier="direct",
        )
    return Document(
        url=url,
        final_url=path.as_uri(),
        status="ok",
        title=path.name,
        markdown=text,
        content_type="text",
        tier="direct",
        fetched_at=datetime.now(UTC),
        stats=DocStats(words=len(text.split()), chars=len(text)),
    )


# None keeps the config's [fallback.firecrawl] enabled setting.
Fallback = Annotated[
    bool | None,
    typer.Option(
        "--fallback/--no-fallback",
        help="Allow or refuse a paid Firecrawl read of a blocked page (default: config)",
    ),
]
FirstPage = Annotated[
    int,
    typer.Option(min=1, help="PDF only: read the window of pages starting at this page"),
]


@app.command()
def scrape(  # noqa: PLR0913, PLR0917 - CLI flags are the specified public interface
    url: str,
    full: bool = False,
    fresh: bool = False,
    max_chars: Annotated[int | None, typer.Option(min=1)] = None,
    offset: Annotated[int | None, typer.Option(min=0)] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    allow_local: bool = False,
    section: Annotated[str | None, typer.Option(help="Number or title from `outline`")] = None,
    images: Annotated[bool, typer.Option(help="List content images as Markdown links")] = False,
    screenshots: Annotated[
        bool, typer.Option(help="Save the page top and its visuals as PNG files")
    ] = False,
    fallback: Fallback = None,
    first_page: FirstPage = 1,
    browser: Annotated[
        BrowserChoice,
        typer.Option(
            help=(
                "Auto follows the login and visitor-check fallback config; public or "
                "connected selects one reader"
            )
        ),
    ] = "auto",
    browser_recovery: Annotated[
        bool | None,
        typer.Option(
            "--browser-recovery/--no-browser-recovery",
            help="Retry a bot challenge in an owned browser (default: config)",
        ),
    ] = None,
    browser_http: Annotated[
        bool | None,
        typer.Option(
            "--browser-http/--no-browser-http",
            help=(
                "Try identified HTTP for public HTML and optional native HTTP for blocked files;"
                " --no-browser-http always renders HTML in Chrome"
            ),
        ),
    ] = None,
    timeout: Annotated[
        float | None, typer.Option(min=0, max=120, help="Hard read deadline in seconds")
    ] = None,
    query: Annotated[
        str | None,
        typer.Option(
            help="Show passages in text output, optionally within --section. Omit --offset."
        ),
    ] = None,
) -> None:
    """Read a URL as Markdown, or save the complete document with -o."""
    _guard(lambda: validate_offset(query, offset))
    settings = _guard(Settings)
    if timeout is not None and timeout <= 0:
        raise typer.BadParameter("timeout must be greater than zero")
    if max_chars is None:
        max_chars = settings.output.default_max_chars
    if urlsplit(url).scheme == "file":
        if browser == "connected":
            raise typer.BadParameter("Connected browser reads require HTTP(S)")
        if not allow_local:
            raise typer.BadParameter("file:// needs --allow-local; it is available only in the CLI")
        document = _guard(lambda: _local_document(url))
        if output and document.ok:
            saved = _guard(
                lambda: save_section(document, section, output, allowed_roots(Path.cwd(), settings))
            )
            document = document.model_copy(update={"saved_path": saved})
    else:
        request = ScrapeRequest(
            cwd=str(Path.cwd()),
            url=url,
            browser=browser,
            options=ScrapeOptions(
                mode="full" if full else "main",
                fresh=fresh,
                include_images=images,
                screenshots=screenshots,
                fallback=fallback,
                first_page=first_page,
                browser_recovery=browser_recovery,
                browser_http=browser_http,
                timeout_s=timeout,
            ),
            save_to=str(output) if output else None,
            section=section if output else None,
        )
        document = _guard(
            lambda: Document.model_validate(request_sync("POST", "/v1/scrape", request))
        )
    if json_output:
        typer.echo(document.model_dump_json(indent=2))
    else:
        typer.echo(
            _guard(lambda: render_document(document, max_chars, offset, section, query=query))
        )
    if not document.ok:
        raise typer.Exit(1)


@app.command()
def availability(  # noqa: PLR0913, PLR0917 - public lookup options
    kind: Kind,
    destination: str,
    start: Annotated[str, typer.Option()],
    end: str | None = None,
    origin: str | None = None,
    adults: int = 1,
    compare: bool = False,
    sort: Order = "price",
    limit: int = 5,
    max_stops: int | None = None,
    max_price: Annotated[
        float | None,
        typer.Option(help="Per fare, vehicle total or average night. Train GBP, others USD."),
    ] = None,
    free_cancellation: bool = False,
    min_rating: float | None = None,
    breakfast: bool = False,
    property_name: str | None = None,
    distance_m: int | None = None,
    pickup_hour: int = 12,
    dropoff_hour: int = 12,
    car_class: CarClass | None = None,
) -> None:
    """Read dated public offers. Use --max-stops 0 for nonstop and --end for checkout or return."""
    values = locals()
    trip = _guard(lambda: Lookup.model_validate(values))
    if trip.unsupported:
        typer.echo(trip.unsupported)
        return

    async def read() -> tuple[Document, Document | None]:
        async with ServiceClient() as client:
            return await read_lookup(client, trip, "cli")

    doc, other = _guard(lambda: asyncio.run(read()))
    typer.echo(render_lookup(trip, doc, other))
    if not doc.ok or (other is not None and not other.ok):
        raise typer.Exit(1)


@app.command()
def outline(
    url: str,
    full: bool = False,
    fresh: bool = False,
    section: Annotated[
        str | None, typer.Option(help="List only this section's subsections")
    ] = None,
    first_page: FirstPage = 1,
) -> None:
    """Show a page's numbered sections with token sizes; read one with scrape --section."""
    request = ScrapeRequest(
        cwd=str(Path.cwd()),
        url=url,
        options=ScrapeOptions(mode="full" if full else "main", fresh=fresh, first_page=first_page),
    )
    document = _guard(lambda: Document.model_validate(request_sync("POST", "/v1/scrape", request)))
    typer.echo(render_outline_document(document, section))
    if not document.ok:
        raise typer.Exit(1)


@app.command()
def search(  # noqa: PLR0913, PLR0917 - Typer exposes each search option.
    query: str,
    count: Annotated[int, typer.Option("-n", min=1, max=50)] = 10,
    time_range: Annotated[TimeRange | None, typer.Option("--time")] = None,
    site: str | None = None,
    scrape_top: Annotated[int, typer.Option("--scrape", min=0, max=5)] = 0,
    max_chars_each: Annotated[
        int,
        typer.Option(
            min=200,
            max=30_000,
            help="Maximum characters of query-relevant passages per --scrape page",
        ),
    ] = 6000,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep", help="Read the first results to rank them and show short matching passages"
        ),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search the web and report engine health, including empty results."""
    request = SearchRequest(
        cwd=str(Path.cwd()),
        query=query,
        options=SearchOptions(
            max_results=count,
            time_range=time_range,
            site=site,
            scrape_top=scrape_top,
            deep=deep,
        ),
    )
    response = _guard(
        lambda: SearchResponse.model_validate(request_sync("POST", "/v1/search", request))
    )
    typer.echo(
        response.model_dump_json(indent=2)
        if json_output
        else _guard(lambda: render_search(response, max_chars_each))
    )


@app.command()
def evidence(  # noqa: PLR0913, PLR0917 - CLI flags are the specified public interface
    question: str,
    max_chars: Annotated[int, typer.Option(min=1000, max=30_000)] = 4000,
    pages: Annotated[int, typer.Option(min=1, max=5)] = 5,
    wait_s: Annotated[float, typer.Option(min=1, max=30)] = 6,
    time_range: Annotated[TimeRange | None, typer.Option("--time", "--time-range")] = None,
    site: str | None = None,
    lang: str | None = None,
    url: Annotated[
        list[str] | None,
        typer.Option("--url", help="Ask these pages instead of searching (up to five)"),
    ] = None,
) -> None:
    """Answer a question from the web: the passages that bear on it, with their sources."""
    from hearth.evidence_client import answer, answer_pages  # noqa: PLC0415

    if url and len(url) > 5:
        raise typer.BadParameter("At most five --url values", param_hint="--url")

    async def run() -> str:
        request = SearchRequest(
            cwd=str(Path.cwd()),
            source="cli",
            query=question,
            options=SearchOptions(time_range=time_range, site=site, lang=lang),
        )
        async with ServiceClient() as client:
            if url:
                return await answer_pages(
                    client, request, tuple(url), wait_s=wait_s, max_chars=max_chars
                )
            return await answer(client, request, pages=pages, wait_s=wait_s, max_chars=max_chars)

    typer.echo(_guard(lambda: asyncio.run(run())))


@app.command("batch-search")
def batch_search(  # noqa: PLR0913, PLR0917 - Typer exposes each shared search option.
    queries: list[str],
    count: Annotated[int, typer.Option("-n", min=1, max=50)] = 10,
    time_range: Annotated[TimeRange | None, typer.Option("--time")] = None,
    site: str | None = None,
    lang: str | None = None,
    categories: str | None = None,
    scrape_top: Annotated[int, typer.Option("--scrape", min=0, max=5)] = 0,
    max_chars_each: Annotated[
        int,
        typer.Option(
            min=200,
            max=30_000,
            help="Maximum characters of query-relevant passages per --scrape page",
        ),
    ] = 6000,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep", help="Read the first results to rank them and show short matching passages"
        ),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search 1-10 queries concurrently and report each query's engine health."""
    request = _guard(
        lambda: BatchSearchRequest(
            cwd=str(Path.cwd()),
            queries=tuple(queries),
            options=SearchOptions(
                max_results=count,
                time_range=time_range,
                site=site,
                lang=lang,
                categories=categories,
                scrape_top=scrape_top,
                deep=deep,
            ),
        )
    )
    responses = _guard(
        lambda: TypeAdapter(tuple[SearchResponse, ...]).validate_python(
            request_sync("POST", "/v1/batch-search", request)
        )
    )
    typer.echo(
        TypeAdapter(tuple[SearchResponse, ...]).dump_json(responses, indent=2).decode()
        if json_output
        else render_batch_search(responses, max_chars_each)
    )


@app.command("batch-scrape")
def batch_scrape(
    urls: list[str],
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    overwrite: bool = False,
    fallback: Fallback = None,
    query: Annotated[
        str | None, typer.Option(help="Show passages for this question from each page.")
    ] = None,
    max_chars_each: Annotated[int, typer.Option(min=1, help="Character budget per page")] = 8000,
) -> None:
    """Read several URLs, optionally replacing a previously indexed output run."""
    request = BatchRequest(
        cwd=str(Path.cwd()),
        urls=tuple(urls),
        options=ScrapeOptions(fallback=fallback),
        out_dir=str(output) if output else None,
        overwrite=overwrite,
    )
    documents = _guard(
        lambda: TypeAdapter(tuple[Document, ...]).validate_python(
            request_sync("POST", "/v1/batch", request)
        )
    )
    typer.echo(render_batch(documents, max_chars_each, query))
    if any(not doc.ok for doc in documents):
        raise typer.Exit(1)


@app.command()
def changes(
    target: Annotated[
        str, typer.Argument(help="pypi:<name>, npm:<name>, github:<owner>/<repo> or a project URL")
    ],
    since: Annotated[str | None, typer.Option(help="YYYY-MM-DD; default twelve months ago")] = None,
    max_chars: Annotated[
        int, typer.Option(min=MIN_MAX_CHARS, max=MAX_MAX_CHARS, help="Size of the whole reply")
    ] = CHANGES_MAX_CHARS,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Releases since a date with their release notes, from the registry and GitHub."""
    from hearth.changes.render import render_changes  # noqa: PLC0415

    request = _guard(
        lambda: ChangesRequest(
            cwd=str(Path.cwd()),
            target=parse_target(target),
            since=parse_since(since, date.today()),
        )
    )
    report = _guard(
        lambda: ChangesReport.model_validate(request_sync("POST", "/v1/changes", request))
    )
    typer.echo(
        report.model_dump_json(indent=2) if json_output else render_changes(report, max_chars)
    )
    if report.error:
        raise typer.Exit(1)


@app.command("map")
def site_map(
    url: str,
    search: str | None = None,
    limit: Annotated[int, typer.Option(min=1, max=50_000)] = 500,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List URLs from a site's sitemaps and start page."""
    request = MapRequest(cwd=str(Path.cwd()), url=url, search=search, limit=limit)
    report = _guard(
        lambda: MapReport.model_validate(request_sync("POST", "/v1/map/report", request))
    )
    if json_output:
        typer.echo(TypeAdapter(tuple[str, ...]).dump_json(report.urls).decode())
        return
    saved = save_map(report.urls, url) if len(report.urls) > MAP_INLINE else None
    typer.echo(render_map(report.urls, saved, report=report))


@app.command()
def crawl(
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
) -> None:
    """Write a robots-aware crawl of the start URL's folder and its index to a directory."""
    request = CrawlRequest(
        cwd=str(Path.cwd()),
        url=url,
        out_dir=str(output),
        overwrite=overwrite,
        options=CrawlOptions(
            limit=limit, max_depth=depth, include=tuple(include or ()), exclude=tuple(exclude or ())
        ),
    )
    report = _guard(
        lambda: CrawlReport.model_validate(request_sync("POST", "/v1/crawl/report", request))
    )
    typer.echo(render_crawl_report(report, inline=CRAWL_INLINE))
    if report.result.failure:
        raise typer.Exit(1)


def _library_crawl(url: str, limit: int, depth: int) -> CrawlResult:
    request = add_request(url, limit, depth, cwd=str(Path.cwd()), source="cli")
    return _guard(lambda: CrawlResult.model_validate(request_sync("POST", "/v1/crawl", request)))


@library_app.command("add")
def library_add(
    url: str,
    limit: Annotated[int | None, typer.Option(min=1, max=500)] = None,
    depth: Annotated[int | None, typer.Option(min=0, max=10)] = None,
) -> None:
    """Mirror the docs subtree at URL (its folder and below) into the library."""
    settings = _guard(Settings).library
    result = _library_crawl(
        url, limit or settings.default_limit, settings.default_depth if depth is None else depth
    )
    live = _guard(lambda: maintain(paths().library, settings))
    typer.echo(
        render_crawl(result, inline=CRAWL_INLINE)
        + "\n\n"
        + render_mirrors(live, paths().library, settings.max_bytes)
    )
    if result.failure:
        raise typer.Exit(1)


@library_app.command("refresh")
def library_refresh(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """Re-crawl every mirror, or the one named by host, host/name or root URL."""
    settings = _guard(Settings).library
    live = _guard(lambda: maintain(paths().library, settings))
    chosen = [
        m
        for m in live
        if name is None or name.rstrip("/") in {m.host, f"{m.host}/{m.name}", m.root.rstrip("/")}
    ]
    if not chosen:
        raise typer.BadParameter(f"No mirror matches {name!r}; see `hearth library list`.")
    for mirror in chosen:
        result = _library_crawl(
            mirror.root, mirror.limit or settings.default_limit, mirror.max_depth
        )
        typer.echo(f"{mirror.host}/{mirror.name}: {len(result.pages)} pages")
    live = _guard(lambda: maintain(paths().library, settings))
    typer.echo(render_mirrors(live, paths().library, settings.max_bytes))


@library_app.command("sync")
def library_sync(
    project: Annotated[Path, typer.Option(help="Project folder with lockfiles")] = Path(),
    limit: Annotated[int, typer.Option(min=1, max=500)] = 100,
    depth: Annotated[int, typer.Option(min=0, max=10)] = 2,
    dry_run: bool = False,
) -> None:
    """Mirror docs for the project's direct dependencies at their locked versions."""
    from hearth.library import sync  # noqa: PLC0415 - registry client only for library sync

    settings = _guard(Settings)
    plans = _guard(lambda: asyncio.run(sync.plan(project, settings)))
    typer.echo(sync.render_plan(plans, project))
    if dry_run:
        return
    chosen = []
    for item in plans:
        for url, pinned in item.roots:
            result = _library_crawl(url, limit, depth)
            if result.pages and result.pages[0].status == "ok":
                chosen.append((item.dependency, url, pinned))
                typer.echo(f"Mirrored {item.dependency.name}: {len(result.pages)} pages, {url}")
                break
            # A missing version slug leaves an empty generation; drop it and try the next root.
            remove_mirror(paths().library, url)
    sync.record(paths().library, project, chosen)
    live = _guard(lambda: maintain(paths().library, settings.library))
    typer.echo(render_mirrors(live, paths().library, settings.library.max_bytes))


@library_app.command("search")
def library_search(
    query: str,
    site: Annotated[str | None, typer.Option(help="Limit to one host")] = None,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 10,
) -> None:
    """Ranked sections with file paths and line ranges; read only those lines."""
    settings = _guard(Settings).library
    library = paths().library
    live = _guard(lambda: maintain(library, settings))
    hits = _guard(
        lambda: LibraryIndex(library).search(query, [m.directory for m in live], site, limit)
    )
    typer.echo(render_hits(query, hits, library))


@library_app.command("list")
def library_list() -> None:
    """Mirrors with their root URLs, pages and size, and the library's budget."""
    settings = _guard(Settings).library
    live = _guard(lambda: maintain(paths().library, settings))
    typer.echo(render_mirrors(live, paths().library, settings.max_bytes))


@library_app.command("remove")
def library_remove(name: str) -> None:
    """Delete a mirror by host, host/name or root URL."""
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
    typer.echo(str(paths().library))


@app.command("crawl-status")
def crawl_status(job_id: str) -> None:
    """Show a crawl job that outlived the initial command."""
    from hearth.daemon.client import ServiceClient  # noqa: PLC0415 - command-specific client

    async def status() -> CrawlReport:
        async with ServiceClient() as client:
            return await client.crawl_status_report(job_id)

    report = _guard(lambda: asyncio.run(status()))
    typer.echo(render_crawl_report(report, inline=CRAWL_INLINE))
    if report.result.failure:
        raise typer.Exit(1)


@app.command()
def mcp(
    tools: Annotated[
        ToolSet | None,
        typer.Option(
            help="all, or small (evidence, scrape, changes, search); default: the mcp.tools setting"
        ),
    ] = None,
) -> None:
    """Run the stdio MCP server."""
    from hearth.mcp_server import main  # noqa: PLC0415 - keep ordinary CLI startup small

    main(tools)


@daemon_app.command("start")
def daemon_start() -> None:
    health = _guard(lambda: asyncio.run(ensure_running()))
    typer.echo(
        f"Daemon running: PID {health.pid}, version {health.version}, build {health.build_id}"
        if health
        else "Daemon is reachable; health response is busy."
    )


@daemon_app.command("stop")
def daemon_stop() -> None:
    stopped = _guard(lambda: asyncio.run(stop_daemon()))
    typer.echo("Daemon stopped." if stopped else "Daemon is not running.")


@daemon_app.command("status")
def daemon_status() -> None:
    health = _guard(lambda: asyncio.run(probe_health()))
    if health is None:
        typer.echo("Daemon is not running.")
        raise typer.Exit(1)
    typer.echo(health.model_dump_json(indent=2))


@daemon_app.command("logs")
def daemon_logs(lines: Annotated[int, typer.Option(min=1)] = 20) -> None:
    def tail() -> str:
        if not paths().log_file.exists():
            return "No daemon logs yet."
        with paths().log_file.open(encoding="utf-8") as stream:
            return "".join(deque(stream, maxlen=lines)).rstrip()

    typer.echo(_guard(tail))


@app.command()
def setup(
    dry_run: Annotated[bool, typer.Option(help="Print the plan without making changes.")] = False,
    quick: Annotated[bool, typer.Option(help="Skip live per-engine doctor queries.")] = False,
) -> None:
    """Prepare the reader and optional local search, then print agent registration commands."""
    from hearth.setup import run_setup  # noqa: PLC0415

    def run() -> int:
        try:
            return run_setup(dry_run=dry_run, quick=quick, emit=typer.echo)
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
) -> None:
    """Check Chrome, daemon, cache, PDF OCR, and individually paced search canaries."""
    # Imported here: the doctor loads Playwright, which no other command needs at start.
    from hearth.doctor import diagnose, render_doctor  # noqa: PLC0415

    report = _guard(lambda: asyncio.run(diagnose(quick=quick)))
    typer.echo(render_doctor(report))
    raise typer.Exit(report.exit_code)


@app.command()
def stats(days: Annotated[int, typer.Option(min=1)] = 7) -> None:
    """Summarise recent requests from the rotated daemon logs."""
    from hearth.stats import collect_stats, render_stats  # noqa: PLC0415

    typer.echo(_guard(lambda: render_stats(asyncio.run(collect_stats(days=days)))))


@cache_app.command("stats")
def cache_stats() -> None:
    typer.echo(_guard(lambda: asyncio.run(SQLiteCache().stats())))


@cache_app.command("clear")
def cache_clear() -> None:
    _guard(lambda: asyncio.run(SQLiteCache().clear()))
    typer.echo("Cache cleared.")


@recovery_app.command("reset")
def recovery_reset() -> None:
    """Delete idle recovery profiles; active readers keep their state until they finish."""
    from hearth.engine.browser_recovery.browser import reset_profiles  # noqa: PLC0415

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


if __name__ == "__main__":
    app()
