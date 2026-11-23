"""Small stdio MCP facade. All work is delegated to the local daemon."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
from functools import wraps
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult
from mcp.types import Tool as ListedTool
from pydantic import Field, ValidationError

from hearth import __version__
from hearth.availability import CarClass, Kind, Lookup, Order, read_lookup, render_lookup
from hearth.changes.render import render_changes
from hearth.changes.target import DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS
from hearth.changes.target import MAX_MAX_CHARS, MIN_MAX_CHARS, parse_since, parse_target
from hearth.config import Settings, paths
from hearth.daemon.client import ServiceClient, ServiceError
from hearth.daemon.lifecycle import DaemonBusy, DaemonUnavailable, SessionOutdated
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
from hearth.evidence_client import answer, answer_pages
from hearth.library import LibraryIndex, maintain, render_hits, render_mirrors
from hearth.library.layout import remove as remove_mirror
from hearth.library.requests import add_request
from hearth.library.sync import plan as plan_sync
from hearth.library.sync import record as record_sync
from hearth.library.sync import render_plan
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    CrawlReport,
    CrawlResult,
    MapReport,
    Mode,
    ScrapeOptions,
    SearchOptions,
    TimeRange,
)
from hearth.output import (
    CRAWL_INLINE,
    MAP_INLINE,
    OutputPathError,
    allowed_roots,
    preflight_mcp_output,
    render_batch,
    render_batch_search,
    render_crawl,
    render_crawl_report,
    render_document,
    render_map,
    render_outline_document,
    render_search,
    save_map,
    write_confined,
)
from hearth.policy_files import PolicyError
from hearth.tool_schema import lean_schema
from hearth.tool_sets import ToolSet, instructions, listed

_SETTINGS = Settings()
DEFAULT_MAX_CHARS = _SETTINGS.output.default_max_chars


class _Server(MCPServer[None]):
    """Lists each tool with a lean input schema (tool_schema.py); calls validate as before.

    `use_tools("small")` lists and answers only the small set (tool_sets.py); a call to
    any other tool then fails exactly as a call to an unknown tool does.
    """

    _listed: frozenset[str] | None = None

    def use_tools(self, tool_set: ToolSet) -> None:
        names = listed(tool_set)
        missing = (names or frozenset()) - {tool.name for tool in self._tool_manager.list_tools()}
        if missing:
            raise ValueError(f"tool set {tool_set!r} names unregistered tools: {sorted(missing)}")
        self._listed = names
        self._lowlevel_server.instructions = instructions(tool_set)

    def _hidden(self, name: str) -> bool:
        return self._listed is not None and name not in self._listed

    async def list_tools(self) -> list[ListedTool]:
        return [
            tool.model_copy(update={"input_schema": lean_schema(tool.input_schema)})
            for tool in await super().list_tools()
            if not self._hidden(tool.name)
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[None, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        if self._hidden(name):
            raise ToolError(f"Unknown tool: {name}")  # the SDK's own words for an unknown name
        return await super().call_tool(name, arguments, context)

    def _tool_input_schema(self, name: str) -> dict[str, Any] | None:
        return None if self._hidden(name) else super()._tool_input_schema(name)


server = _Server(
    "hearth",
    version=__version__,
    instructions=instructions("all"),
    log_level="WARNING",
)


# The signed-in browser is opt-in (connected_browser.allow_mcp). An install without it does
# not pay for its instructions on every turn of every session.
_CONNECTED_BROWSER = (
    "browser='connected' reads an unprotected HTML page in the owner's Chrome. "
    "Auto may use it for sign-in and subscription previews. Use browser='public' for public only."
    if _SETTINGS.connected_any_site.enabled and _SETTINGS.connected_mcp
    else (
        "browser='connected' explicitly uses the granted signed-in browser session. This "
        "experimental HTML read is uncached. Default auto mode tries the public reader first. "
        "A login page at a configured login_fallback_origins site, or a visitor check at a "
        "connected_check_fallback site with a limits entry, can trigger one signed-in read. Use "
        "browser='public' for public-only reads. Inputs, editable drafts and frames "
        "are omitted; files and screenshots are unsupported. Page scripts run normally. "
        "Each offset re-reads the live page; use save_to for a stable long-document copy."
    )
    if _SETTINGS.connected_mcp
    else "browser='connected' (a signed-in session) is switched off in this install."
)


def _error_reason(exc: Exception) -> str:
    if isinstance(exc, PolicyError) or (
        isinstance(exc, ValidationError)
        and any(
            isinstance(error.get("ctx", {}).get("error"), PolicyError)
            for error in exc.errors(include_input=False)
        )
    ):
        return "Policy configuration could not be loaded. Check the local policy files."
    if isinstance(exc, SessionOutdated):
        return str(exc)  # a fixed sentence that tells the person what to do
    if isinstance(exc, DaemonBusy):
        return "The local daemon is running, but its health reply timed out."
    if isinstance(exc, DaemonUnavailable):
        # Startup errors may contain raw daemon stderr, including local policy paths.
        return "Local daemon is unavailable. Check hearth daemon status and local daemon logs."
    reason = (
        "; ".join(str(error["msg"]) for error in exc.errors(include_input=False))
        if isinstance(exc, ValidationError)
        else str(exc)
    )
    return " ".join(reason.split())


def _output_refusal(reason: str) -> str:
    return (
        f"Hearth refused this request: {reason}\n"
        "Allowed output: non-hidden paths inside the client's working directory, "
        "system temporary directories, $HEARTH_HOME/out, or configured extra roots. "
        "Saved documents require .md, .markdown, .txt, or .json. "
        "MCP cannot overwrite existing files. Choose a new output path and try again."
    )


def _output_errors[**P](tool: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
    """Keep request validation inside the MCP result boundary, before opening a client."""

    @wraps(tool)
    async def result(*args: P.args, **kwargs: P.kwargs) -> str:
        try:
            return await tool(*args, **kwargs)
        except OutputPathError as exc:
            return _output_refusal(_error_reason(exc))
        except ValidationError as exc:
            # Pydantic retains the distinct validator exception in its context.
            if all(
                isinstance(error.get("ctx", {}).get("error"), OutputPathError)
                for error in exc.errors(include_input=False)
            ):
                return _output_refusal(_error_reason(exc))
            return f"Hearth could not complete this request: {_error_reason(exc)}"
        except (ValueError, OSError) as exc:
            return f"Hearth could not complete this request: {_error_reason(exc)}"

    return result


def _crawl_reply(result: CrawlResult) -> str:
    return render_crawl(result, inline=CRAWL_INLINE)


def _crawl_report_reply(report: CrawlReport) -> str:
    return render_crawl_report(report, inline=CRAWL_INLINE)


def _project_folder(project: str | None) -> Path:
    folder = Path(project).expanduser() if project else Path.cwd()
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"project is not a folder: {folder}. Pass an absolute path.")
    return folder


async def _call[T](
    fetch: Callable[[ServiceClient], Awaitable[T]], render: Callable[[T], str]
) -> str:
    try:
        async with ServiceClient() as client:
            return render(await fetch(client))
    except (DaemonUnavailable, ServiceError, ValidationError, ValueError, OSError) as exc:
        return f"Hearth could not complete this request: {_error_reason(exc)}"


@server.tool(
    description=(
        "Flight/calendar: airport codes, 1 adult. max_stops=0 nonstop. Calendar: Alaska lows. "
        "Compare matches one-way Google fares. Stays need checkout, max_price/night. "
        "Hotel: 'landmark, city'. Car: airport, local hours, adults=seats needed. "
        "Train: London-Paris GBP. Others USD. Limit 1-20."
    ),
    structured_output=False,
)
@_output_errors
async def availability(  # noqa: PLR0913, PLR0917 - public lookup options
    kind: Kind,
    destination: str,
    start: date,
    end: date | None = None,
    origin: str | None = None,
    adults: int = 1,
    compare: bool = False,
    sort: Order = "price",
    limit: int = 5,
    max_stops: int | None = None,
    max_price: float | None = None,
    free_cancellation: bool = False,
    min_rating: float | None = None,
    breakfast: bool = False,
    property_name: str | None = None,
    distance_m: int | None = None,
    pickup_hour: int = 12,
    dropoff_hour: int = 12,
    car_class: CarClass | None = None,
) -> str:
    trip = Lookup.model_validate(locals())
    if trip.unsupported:
        return trip.unsupported
    return await _call(
        lambda client: read_lookup(client, trip, "mcp"), lambda docs: render_lookup(trip, *docs)
    )


@server.tool(
    description=(
        "Read one known public URL as Markdown, including PDFs and text files. "
        "Video pages (YouTube, Vimeo, TED, Loom) return metadata, chapters and a "
        "timestamped transcript; each [mm:ss] marks when the words after it are spoken. "
        "Results are cached for a day; fresh=true refetches. "
        "Pass query for relevant passages or JSON/XML fields within max_chars. Use section to "
        "narrow a page first. Use offset only without query. "
        "images=true lists content images as Markdown links; SVG diagrams always include "
        "their text labels. screenshots=true saves the page top and its charts, figures and "
        "visuals as PNG files and lists their paths, for agents that can view images. "
        "Use offset to continue a truncated page, or save_to for large pages. "
        "A long PDF is read a window of pages at a time and the reply says which pages it "
        "holds; first_page=N reads the window starting at page N. "
        "A blocked or gone page may come back as an open-access copy of the same paper or "
        "the Internet Archive's dated copy; the header then says 'Read instead' and why. "
        "fallback=false refuses a paid Firecrawl read of a blocked page; by default the "
        "user's config decides. browser_recovery=true automatically retries a bot challenge "
        "in an owned background browser; false disables it; omitted uses config (default on). "
        "browser_http=true requests HTML as Hearth first and renders complex pages in Chrome. "
        "For blocked files it enables the optional native transport. Default off. "
        "browser_http=false always renders the page in Chrome, also on a site that "
        "config reads over plain HTTP. "
        "timeout_s is a hard limit up to 120 seconds. Omitted uses 30 seconds for the ordinary "
        "read and permits recovery extensions up to 120 seconds total. "
        "Logins need the user's browser; a blocked result that names "
        "`hearth unlock` is for the user to run, then retry once. " + _CONNECTED_BROWSER
    ),
    structured_output=False,
)
@_output_errors
async def scrape(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    url: str,
    max_chars: Annotated[int, Field(ge=1)] = DEFAULT_MAX_CHARS,
    offset: Annotated[int | None, Field(ge=0)] = None,
    mode: Mode = "main",
    fresh: bool = False,
    save_to: str | None = None,
    fallback: bool | None = None,
    section: str | None = None,
    images: bool = False,
    screenshots: bool = False,
    first_page: Annotated[int, Field(ge=1)] = 1,
    browser_recovery: bool | None = None,
    browser_http: bool | None = None,
    browser: BrowserChoice = "auto",
    timeout_s: Annotated[float | None, Field(gt=0, le=120)] = None,
    query: str | None = None,
) -> str:
    validate_offset(query, offset)
    request = await asyncio.to_thread(
        ScrapeRequest,
        cwd=str(Path.cwd()),
        source="mcp",
        url=url,
        browser=browser,
        options=ScrapeOptions(
            mode=mode,
            fresh=fresh,
            fallback=fallback,
            include_images=images,
            screenshots=screenshots,
            first_page=first_page,
            browser_recovery=browser_recovery,
            browser_http=browser_http,
            timeout_s=timeout_s,
        ),
        save_to=save_to,
        section=section if save_to else None,
    )
    return await _call(
        lambda client: client.scrape(request),
        lambda doc: render_document(doc, max_chars, offset, section, query=query),
    )


@server.tool(
    description=(
        "Map a long page before reading it: numbered headings with token sizes, in a few "
        "hundred tokens. Then call scrape with section set to a number or title to read only "
        "that part. A document with more than 80 sections lists its upper levels; pass "
        "section here to list one section's subsections. Works on documentation, PDFs "
        "(bookmarks become sections; first_page=N maps a long PDF's window starting at "
        "page N) and video transcripts (chapters)."
    ),
    structured_output=False,
)
@_output_errors
async def outline(
    url: str,
    mode: Mode = "main",
    fresh: bool = False,
    section: str | None = None,
    first_page: Annotated[int, Field(ge=1)] = 1,
) -> str:
    request = await asyncio.to_thread(
        ScrapeRequest,
        cwd=str(Path.cwd()),
        source="mcp",
        url=url,
        options=ScrapeOptions(mode=mode, fresh=fresh, first_page=first_page),
    )
    return await _call(
        lambda client: client.scrape(request), lambda doc: render_outline_document(doc, section)
    )


@server.tool(
    description=(
        "Read public URLs. Pass query for matching passages within max_chars_each per page. "
        "Repeated passages refer to the earlier URL. Keeps completed pages on timeout. "
        "Use out_dir to save the full pages."
    ),
    structured_output=False,
)
@_output_errors
async def batch_scrape(
    urls: Annotated[list[str], Field(min_length=1, max_length=100)],
    max_chars_each: Annotated[int, Field(ge=1)] = 8000,
    out_dir: str | None = None,
    fallback: bool | None = None,
    query: str | None = None,
) -> str:
    request = await asyncio.to_thread(
        BatchRequest,
        cwd=str(Path.cwd()),
        source="mcp",
        urls=tuple(urls),
        options=ScrapeOptions(fallback=fallback),
        out_dir=out_dir,
    )
    return await _call(
        lambda client: client.batch(request), lambda docs: render_batch(docs, max_chars_each, query)
    )


@server.tool(
    description=(
        "Discover public URLs with search-engine health. An explicit comparison of three "
        "named items can search each separately. deep=true reads the first results to order "
        "them, marks unreadable pages and adds short matching page passages and available "
        "publication dates. Allow about 10 seconds more. scrape_top returns longer passages "
        "within max_chars_each (default 6,000); scrape a result to read all of it."
    ),
    structured_output=False,
)
async def search(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    query: str,
    max_results: Annotated[int, Field(ge=1, le=50)] = 10,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: str | None = None,
    categories: str | None = None,
    scrape_top: Annotated[int, Field(ge=0, le=5)] = 0,
    max_chars_each: Annotated[int, Field(ge=200, le=30_000)] = 6000,
    deep: bool = False,
) -> str:
    request = SearchRequest(
        cwd=str(Path.cwd()),
        query=query,
        options=SearchOptions(
            max_results=max_results,
            time_range=time_range,
            site=site,
            lang=lang,
            categories=categories,
            scrape_top=scrape_top,
            deep=deep,
        ),
    )
    return await _call(
        lambda client: client.search(request),
        lambda response: render_search(response, max_chars_each),
    )


@server.tool(
    description=(
        "Answer a question from the web in one call. evidence searches, reads the first "
        "pages and returns the passages that bear on the question, best source first, each "
        "under a numbered source with its URL, how it was read and its dates, all within "
        "max_chars. Use it when you want the answer rather than a list of links, also for "
        "facts newer than your training (versions, releases, recent events): a site's own "
        "API or page comes before pages that quote it, so check the dates when sources "
        "disagree. It reads the pages for at most wait_s seconds after the search (with urls: "
        "after the request arrives), reads a page listed twice once, and says which results it "
        "could not read. Pass urls (up to five, the most authoritative first) to ask the question "
        "of pages you already have instead of searching. Use search to list URLs and scrape "
        "to read one page in full."
    ),
    structured_output=False,
)
@_output_errors
async def evidence(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    question: Annotated[str, Field(min_length=1, max_length=4096)],
    max_chars: Annotated[int, Field(ge=1000, le=30_000)] = 4000,
    pages: Annotated[int, Field(ge=1, le=5)] = 5,
    wait_s: Annotated[float, Field(ge=1, le=30)] = 6,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: str | None = None,
    urls: Annotated[list[str], Field(min_length=1, max_length=5)] | None = None,
) -> str:
    request = SearchRequest(
        cwd=str(Path.cwd()),
        source="mcp",
        query=question,
        options=SearchOptions(time_range=time_range, site=site, lang=lang),
    )
    if urls:
        named = tuple(urls)
        return await _call(
            lambda client: answer_pages(client, request, named, wait_s=wait_s, max_chars=max_chars),
            str,
        )
    return await _call(
        lambda client: answer(client, request, pages=pages, wait_s=wait_s, max_chars=max_chars),
        str,
    )


@server.tool(
    description=(
        "Search 1-10 queries concurrently with individual engine health. deep=true reads "
        "the first results of each query before ordering them (slower; see search). "
        "scrape_top shows passages for each search query within max_chars_each "
        "characters."
    ),
    structured_output=False,
)
@_output_errors
async def batch_search(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    queries: Annotated[list[str], Field(min_length=1, max_length=10)],
    max_results: Annotated[int, Field(ge=1, le=50)] = 10,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: str | None = None,
    categories: str | None = None,
    scrape_top: Annotated[int, Field(ge=0, le=5)] = 0,
    max_chars_each: Annotated[int, Field(ge=200, le=30_000)] = 6000,
    deep: bool = False,
) -> str:
    request = BatchSearchRequest(
        cwd=str(Path.cwd()),
        source="mcp",
        queries=tuple(queries),
        options=SearchOptions(
            max_results=max_results,
            time_range=time_range,
            site=site,
            lang=lang,
            categories=categories,
            scrape_top=scrape_top,
            deep=deep,
        ),
    )
    return await _call(
        lambda client: client.batch_search(request),
        lambda responses: render_batch_search(responses, max_chars_each),
    )


@server.tool(
    name="map",
    description=(
        "List same-site URLs from sitemaps (robots.txt, indexes, gzip, text, the path's own "
        "sitemap) and the start page; no recursive page crawl. URLs under the asked path come "
        "first. More than 100 URLs come back as a summary by section with a sample, and every "
        "URL is written to a file (one per line). save_to accepts a new, non-hidden document "
        "path ending in .md, .markdown, .txt or .json."
    ),
    structured_output=False,
)
@_output_errors
async def site_map(
    url: str,
    search: str | None = None,
    limit: Annotated[int, Field(ge=1, le=50_000)] = 500,
    save_to: str | None = None,
) -> str:
    request = MapRequest(cwd=str(Path.cwd()), url=url, search=search, limit=limit)

    roots: tuple[Path, ...] = ()
    target = None
    if save_to is not None:
        roots = allowed_roots(request.cwd, Settings())
        target = preflight_mcp_output(request.cwd, save_to, roots)

    def render(report: MapReport) -> str:
        urls = report.urls
        if target is None:
            saved = save_map(urls, url) if len(urls) > MAP_INLINE else None
            return render_map(urls, saved, report=report)
        saved = write_confined(target, "\n".join(urls) + "\n", roots, follow_file=False)
        return render_map(urls, saved=saved, report=report)

    return await _call(lambda client: client.map_report(request), render)


@server.tool(
    description=(
        "Crawl a public site into Markdown files, respecting robots.txt. Without include it "
        "stays in the start URL's folder (after redirects); include globs match paths, "
        '["/*"] is the whole site. Long runs return a job id.'
    ),
    structured_output=False,
)
@_output_errors
async def crawl(
    url: str,
    out_dir: str,
    limit: Annotated[int, Field(ge=1, le=500)] = 25,
    max_depth: Annotated[int, Field(ge=0, le=10)] = 2,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> str:
    request = await asyncio.to_thread(
        CrawlRequest,
        cwd=str(Path.cwd()),
        source="mcp",
        url=url,
        out_dir=out_dir,
        options=CrawlOptions(
            limit=limit,
            max_depth=max_depth,
            include=tuple(include or ()),
            exclude=tuple(exclude or ()),
        ),
    )
    return await _call(lambda client: client.crawl_report(request), _crawl_report_reply)


@server.tool(
    description="Read progress or the final file index for a crawl job returned by crawl.",
    structured_output=False,
)
async def crawl_status(job_id: str) -> str:
    return await _call(lambda client: client.crawl_status_report(job_id), _crawl_report_reply)


@server.tool(
    description=(
        "Releases of a library since a date, newest first, with the project's own release "
        "notes from its package registry and GitHub releases. Call it before using or "
        "upgrading a library, with since set to your training cutoff, to learn what changed "
        "after it: new versions, breaking changes, removals and deprecations. target is "
        "pypi:<name>, npm:<name>, github:<owner>/<repo> or a PyPI, npm or GitHub project URL; "
        "since is YYYY-MM-DD (default: twelve months ago); max_chars (1,500-30,000) bounds "
        "the whole reply, which names any notes it had to cut."
    ),
    structured_output=False,
)
@_output_errors
async def changes(
    target: str,
    since: str | None = None,
    max_chars: Annotated[int, Field(ge=MIN_MAX_CHARS, le=MAX_MAX_CHARS)] = CHANGES_MAX_CHARS,
) -> str:
    request = ChangesRequest(
        cwd=str(Path.cwd()),
        source="mcp",
        target=parse_target(target),
        since=parse_since(since, date.today()),
    )
    return await _call(
        lambda client: client.changes(request), lambda report: render_changes(report, max_chars)
    )


@server.tool(
    description=(
        "Mirror a documentation subtree as local Markdown files (the URL's folder and below), "
        "so later questions are answered from library_search instead of the web. Refreshing "
        "writes a new generation; the old one stays until the new crawl completes."
    ),
    structured_output=False,
)
@_output_errors
async def library_add(
    url: str,
    limit: Annotated[int, Field(ge=1, le=500)] = 200,
    max_depth: Annotated[int, Field(ge=0, le=10)] = 3,
) -> str:
    request = await asyncio.to_thread(
        add_request, url, limit, max_depth, cwd=str(Path.cwd()), source="mcp"
    )

    def summary(result: CrawlResult) -> str:
        settings = Settings()
        live = maintain(paths().library, settings.library)
        mirrors = render_mirrors(live, paths().library, settings.library.max_bytes)
        return _crawl_reply(result) + "\n\n" + mirrors

    return await _call(lambda client: client.crawl(request), summary)


@server.tool(
    description=(
        "Search mirrored documentation. Returns ranked sections as file paths with line "
        "ranges and the source URL; read only those lines (or scrape the URL with section)."
    ),
    structured_output=False,
)
@_output_errors
async def library_search(
    query: str, site: str | None = None, limit: Annotated[int, Field(ge=1, le=50)] = 10
) -> str:
    def run() -> str:
        settings = Settings()
        library = paths().library
        live = maintain(library, settings.library)
        hits = LibraryIndex(library).search(query, [m.directory for m in live], site, limit)
        return render_hits(query, hits, library)

    return await asyncio.to_thread(run)


@server.tool(
    description=(
        "Mirror documentation for a project's direct dependencies at their locked versions "
        "(uv.lock, requirements*.txt, package-lock.json, Cargo.lock, go.mod). Pass project, "
        "the absolute path of the folder holding the lockfile: the default is this server's "
        "working directory, which is often not the repository you are in. dry_run lists the "
        "docs it would mirror. Long syncs continue in the background."
    ),
    structured_output=False,
)
@_output_errors
async def library_sync(
    dry_run: bool = False,
    pages_each: Annotated[int, Field(ge=1, le=200)] = 60,
    project: str | None = None,
) -> str:
    settings = await asyncio.to_thread(Settings)
    folder = await asyncio.to_thread(_project_folder, project)
    plans = await plan_sync(folder, settings)
    lines = [render_plan(plans, folder)]
    if dry_run:
        return lines[0]
    chosen = []
    async with ServiceClient() as client:
        for item in plans:
            for url, pinned in item.roots:
                request = await asyncio.to_thread(
                    add_request, url, pages_each, 2, cwd=str(folder), source="mcp"
                )
                result = await client.crawl(request)
                if (result.pages and result.pages[0].status == "ok") or not result.done:
                    chosen.append((item.dependency, url, pinned))
                    lines.append(f"Mirrored {item.dependency.name} from {url}")
                    break
                await asyncio.to_thread(remove_mirror, paths().library, url)
    await asyncio.to_thread(record_sync, paths().library, folder, chosen)
    live = await asyncio.to_thread(maintain, paths().library, settings.library)
    lines.append(render_mirrors(live, paths().library, settings.library.max_bytes))
    return "\n".join(lines)


@server.tool(
    description="List mirrored documentation: sites, root URLs, pages and size.",
    structured_output=False,
)
@_output_errors
async def library_list() -> str:
    def run() -> str:
        settings = Settings()
        live = maintain(paths().library, settings.library)
        return render_mirrors(live, paths().library, settings.library.max_bytes)

    return await asyncio.to_thread(run)


def main(tool_set: ToolSet | None = None) -> None:
    """Serve over stdio; `tool_set` (the `--tools` argument) overrides `[mcp] tools`."""
    server.use_tools(tool_set or _SETTINGS.mcp.tools)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
