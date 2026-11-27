"""Installed definitions and implementation of the web-reading tools."""

import asyncio
from dataclasses import replace
from datetime import date
from typing import Annotated

from pydantic import Field, StrictInt, StrictStr, TypeAdapter, ValidationError
from starlette.responses import StreamingResponse

from hearth.availability_types import CarClassInput, Kind, Order
from hearth.cars.contracts import CarQuery, ListingSort, Market, SaleState, Topic, report_json
from hearth.cars.contracts import Kind as CarKind
from hearth.changes.latest import render_latest, render_runtime
from hearth.changes.render import render_changes
from hearth.changes.target import DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS
from hearth.changes.target import MAX_MAX_CHARS, MIN_MAX_CHARS, parse_since, parse_target
from hearth.config import OutputSettings, Settings
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.daemon.client import _job_path
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.schemas import (
    BatchRowRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
)
from hearth.daemon.tool_registry import tool
from hearth.daemon.tool_support import current
from hearth.document_output import validate_offset
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    CrawlReport,
    Mode,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    TimeRange,
)
from hearth.output import (
    CRAWL_INLINE,
    MAP_INLINE,
    allowed_roots,
    preflight_mcp_output,
    render_batch,
    render_batch_search,
    render_crawl_report,
    render_document,
    render_map,
    render_outline_document,
    render_search,
    save_map,
    write_confined,
)
from hearth.read_focus import focused
from hearth.records_runtime import runtime_name

try:
    _SETTINGS: Settings | None = Settings()
except (ValueError, OSError):
    # The stdio catalog must remain available even with a broken daemon configuration.
    _SETTINGS = None

DEFAULT_MAX_CHARS = (
    _SETTINGS.output.default_max_chars if _SETTINGS else OutputSettings().default_max_chars
)
# An evidence call's read window when the caller sets none (docs/DESIGN.md section 10).
DEFAULT_EVIDENCE_WAIT_S = 6.0
_SEARCH_RESPONSES = TypeAdapter(tuple[SearchResponse, ...])
_URLS = TypeAdapter(tuple[str, ...])


async def _crawl_reply(report: CrawlReport) -> Reply:
    text = await asyncio.to_thread(render_crawl_report, report, inline=CRAWL_INLINE)
    return Reply(text=text, failed=bool(report.result.failure))


# The signed-in browser is opt-in (connected_browser.allow_mcp). An install without it does
# not pay for its instructions on every turn of every session.
_CONNECTED_BROWSER = (
    "browser='connected' reads an unprotected HTML page in the owner's Chrome. "
    "Auto may use it for sign-in and subscription previews. Use browser='public' for public only."
    if _SETTINGS and _SETTINGS.connected_any_site.enabled and _SETTINGS.connected_mcp
    else (
        "browser='connected' explicitly uses the granted signed-in browser session. This "
        "experimental HTML read is uncached. Default auto mode tries the public reader first. "
        "A login page at a configured login_fallback_origins site, or a visitor check at a "
        "connected_check_fallback site with a limits entry, can trigger one signed-in read. Use "
        "browser='public' for public-only reads. Inputs, editable drafts and frames "
        "are omitted; files and screenshots are unsupported. Page scripts run normally. "
        "Each offset re-reads the live page; use save_to for a stable long-document copy."
    )
    if _SETTINGS and _SETTINGS.connected_mcp
    else "browser='connected' (a signed-in session) is switched off in this install."
)


@tool(description="Public travel lookup.")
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
    car_class: CarClassInput | None = None,
) -> Reply:
    values = locals()
    from hearth.availability import Lookup, read_lookup, render_lookup  # noqa: PLC0415

    call = current.get()
    try:
        trip = Lookup.model_validate(values)
    except ValidationError as error:
        from hearth.availability.arguments import argument_error  # noqa: PLC0415

        return Reply(text=argument_error(error, call.body.source), failed=True)
    if trip.unsupported:
        return Reply(text=trip.unsupported)
    pages = await read_lookup(call, trip, call.body.source)
    text = await asyncio.to_thread(render_lookup, trip, *pages)
    return Reply(text=text, failed=not any(d and d.ok for d in pages))


@tool(description="Public car lookup.")
async def cars(  # noqa: PLR0913, PLR0917 - public car query selectors
    kind: CarKind,
    make: StrictStr | None = None,
    model: StrictStr | None = None,
    trim: StrictStr | None = None,
    years: tuple[StrictInt | None, StrictInt | None] | None = None,
    price_usd: tuple[StrictInt | None, StrictInt | None] | None = None,
    miles: tuple[StrictInt | None, StrictInt | None] | None = None,
    zip: StrictStr | None = None,
    radius_mi: StrictInt | None = None,
    market: Market | None = None,
    state: SaleState | None = None,
    vin: StrictStr | None = None,
    vins: tuple[StrictStr, ...] | None = None,
    sort: ListingSort | None = None,
    urls: tuple[StrictStr, ...] | None = None,
    topic: Topic | None = None,
    limit: StrictInt | None = None,
) -> Reply:
    arguments = locals().copy()
    arguments.pop("vins")
    if limit is None:
        arguments["limit"] = 10 if kind == "listings" else 5
    from hearth.cars.reader import PublicReader, argument_error  # noqa: PLC0415
    from hearth.cars.registry import require_providers  # noqa: PLC0415
    from hearth.cars.render import render  # noqa: PLC0415
    from hearth.cars.service import CarArgumentError, research  # noqa: PLC0415

    call = current.get()
    try:
        if vins is not None:
            if kind != "compare" or urls or vin or not 2 <= len(vins) <= 5:
                raise CarArgumentError("Compare accepts 2 to 5 VINs or URLs.")
            arguments["vin"] = vins[0]
        query = CarQuery.model_validate(arguments)
        from hearth.daemon.offer_history import history_web  # noqa: PLC0415
        from hearth.daemon.offer_model import model_reply, model_topic  # noqa: PLC0415
        from hearth.daemon.offer_reads import PublicReads  # noqa: PLC0415

        families = require_providers()
        engine = call.reads.service.engine
        if model_topic(query, legacy=True):
            return await model_reply(
                query, engine, families, json_output=call.body.json_output, legacy=True
            )
        pool = PublicReads()
        read = pool.wrap(PublicReader(engine, query, families=families))
        web = history_web(call, pool) if query.kind == "history" and query.topic is None else None
        report = await research(
            query, read, families=families, vin_selectors=vins or (), history_web=web
        )
    except ValidationError as error:
        return Reply(text=argument_error(error), tool_error=True)
    except CarArgumentError as error:
        return Reply(text=str(error), tool_error=True)
    text = await (
        asyncio.to_thread(report_json, report)
        if call.body.json_output
        else asyncio.to_thread(render, report, query)
    )
    return Reply(text=text, failed=not report.rows)


@tool(
    description=(
        "Read a URL (HTTPS assumed if omitted). query selects passages, JSON/XML fields or a "
        "path ($.results[0]). For CSV/XLSX, pass row values and the exact column name. "
        "Use section for a heading, offset without "
        "query for paging, or save_to for the full text. Long PDFs: first_page starts the next "
        "window. Video reads include timestamped transcripts. fresh=true bypasses cache. "
        "mode='full' includes surrounding page content. images=true lists links; "
        "screenshots=true saves PNGs. 'Read instead' identifies copies. "
        "fallback=false disables paid Firecrawl. browser_recovery overrides challenge retry; "
        "browser_http=false forces rendering for HTML. timeout_s caps the read. "
        "When told to use hearth unlock, ask the user before retrying. " + _CONNECTED_BROWSER
    ),
)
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
) -> Reply:
    call = current.get()
    validate_offset(query, offset)
    if "max_chars" not in call.body.arguments:
        max_chars = call.reads.service.gate.settings.output.default_max_chars
    request = await asyncio.to_thread(
        ScrapeRequest,
        cwd=call.body.cwd,
        source=call.body.source,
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
        overwrite=call.body.overwrite,
    )
    with focused(query if not (save_to or section) else None, max_chars):
        doc = await call.scrape(request)
    return await call.model_reply(
        doc,
        lambda: render_document(doc, max_chars, offset, section, query=query),
        failed=not doc.ok,
    )


@tool(
    description=(
        "Map a long page before reading it: numbered headings with token sizes, in a few "
        "hundred tokens. Then call scrape with section set to a number or title to read only "
        "that part. A document with more than 80 sections lists its upper levels; pass "
        "section here to list one section's subsections. Works on documentation, PDFs "
        "(bookmarks become sections; first_page=N maps a long PDF's window starting at "
        "page N) and video transcripts (chapters)."
    ),
)
async def outline(
    url: str,
    mode: Mode = "main",
    fresh: bool = False,
    section: str | None = None,
    first_page: Annotated[int, Field(ge=1)] = 1,
) -> Reply:
    call = current.get()
    request = await asyncio.to_thread(
        ScrapeRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        url=url,
        options=ScrapeOptions(mode=mode, fresh=fresh, first_page=first_page),
    )
    doc = await call.scrape(request)
    return await call.model_reply(
        doc, lambda: render_outline_document(doc, section), failed=not doc.ok
    )


@tool(
    description=(
        "Read public URLs; a blocked page may get one read in the user's Chrome. "
        "Pass query for matching passages or CSV/XLSX rows within "
        "max_chars_each per page. Repeated passages refer to the earlier URL. Keeps "
        "completed pages on timeout. Use out_dir to save the full pages."
    ),
)
async def batch_scrape(
    urls: Annotated[list[str], Field(min_length=1, max_length=100)],
    max_chars_each: Annotated[int, Field(ge=1)] = 8000,
    out_dir: str | None = None,
    fallback: bool | None = None,
    query: str | None = None,
) -> Reply | StreamingResponse:
    call = current.get()
    request = await asyncio.to_thread(
        BatchRowRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        urls=tuple(urls),
        query=query,
        max_chars_each=max_chars_each,
        options=ScrapeOptions(fallback=fallback),
        out_dir=out_dir,
        overwrite=call.body.overwrite,
    )
    if call.request.headers.get("Accept") == BATCH_REPLY_MEDIA:
        from hearth.daemon.rendered_batch import stream_batch  # noqa: PLC0415 - execution only

        return await stream_batch(call, request, max_chars_each, query)
    docs = await call.reads.batch(request, call.request)
    text = await asyncio.to_thread(render_batch, docs, max_chars_each, query)
    # A batch fails only when no page was read; the reply names each one that was not.
    return Reply(text=text, failed=not any(doc.ok for doc in docs))


@tool(
    description=(
        "Find public URLs and snippets. Matched publisher records are marked Primary source. "
        "Use evidence for a question, or scrape(url, query) "
        "when you have the right URL. deep=true reads top pages for ranking, dates and short "
        "passages. scrape_top adds passages or matching CSV/XLSX rows (max_chars_each per page); "
        "fallback=false disables paid Firecrawl for those reads."
    ),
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
    fallback: bool | None = None,
) -> Reply:
    call = current.get()
    request = SearchRequest(
        cwd=call.body.cwd,
        query=query,
        options=SearchOptions(
            max_results=max_results,
            time_range=time_range,
            site=site,
            lang=lang,
            categories=categories,
            scrape_top=scrape_top,
            deep=deep,
            fallback=fallback,
        ),
    )
    response = await call.search(request)
    return await call.model_reply(response, lambda: render_search(response, max_chars_each))


@tool(
    description=(
        "Find citable passages for a question. Searches then reads up to five pages. Pass "
        "urls to compare up to five known sources without searching; for one known URL use "
        "scrape(url, query) for a focused read. For CSV/XLSX include row values and the exact "
        "column name in question. Keep the named publisher, date and field in "
        "question. Snippets can differ from page contents; check source dates. wait_s "
        "(default 6) runs after the search (with urls: after the request arrives). Left "
        "unset, the reply may wait up to 6 s more for a top-three result still being read, "
        "and every named url is asked despite hearth's own pacing; a set wait_s is a hard "
        "limit. Named pages can use the owner's browser when any-site mode is enabled."
    ),
)
async def evidence(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    question: Annotated[str, Field(min_length=1, max_length=4096)],
    max_chars: Annotated[int, Field(ge=1000, le=30_000)] = 4000,
    pages: Annotated[int, Field(ge=1, le=5)] = 5,
    wait_s: Annotated[float | None, Field(ge=1, le=30)] = None,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: str | None = None,
    urls: Annotated[list[str], Field(min_length=1, max_length=5)] | None = None,
) -> Reply:
    from hearth.evidence_client import answer, answer_pages  # noqa: PLC0415 - execution only

    # Left unset, the window may stretch for the first results or named pages; set, it holds.
    default = wait_s is None
    wait = DEFAULT_EVIDENCE_WAIT_S if wait_s is None else wait_s

    call = current.get()
    request = SearchRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        query=question,
        options=SearchOptions(time_range=time_range, site=site, lang=lang),
    )
    if urls:
        text = await answer_pages(
            replace(call, named_question=question),
            request,
            tuple(urls),
            wait_s=wait,
            max_chars=max_chars,
            named=default,
        )
    else:
        text = await answer(
            call, request, pages=pages, wait_s=wait, max_chars=max_chars, extend=default
        )
    return Reply(text=text)


@tool(
    description=(
        "Search 1-10 queries concurrently with individual engine health. deep=true reads "
        "the first results of each query before ordering them (slower; see search). "
        "scrape_top shows passages for each search query within max_chars_each "
        "characters; fallback=false disables paid Firecrawl for those reads."
    ),
)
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
    fallback: bool | None = None,
) -> Reply:
    call = current.get()
    request = BatchSearchRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        queries=tuple(queries),
        options=SearchOptions(
            max_results=max_results,
            time_range=time_range,
            site=site,
            lang=lang,
            categories=categories,
            scrape_top=scrape_top,
            deep=deep,
            fallback=fallback,
        ),
    )
    responses = await call.reads.batch_search(request, call.request)
    if call.body.json_output:
        return await call.finish(lambda: _SEARCH_RESPONSES.dump_json(responses, indent=2).decode())
    return await call.finish(render_batch_search, responses, max_chars_each)


@tool(
    name="map",
    description=(
        "List same-site URLs from sitemaps (robots.txt, indexes, gzip, text, the path's own "
        "sitemap) and the start page; no recursive page crawl. URLs under the asked path come "
        "first. More than 100 URLs come back as a summary by section with a sample, and every "
        "URL is written to a file (one per line). save_to accepts a new, non-hidden document "
        "path ending in .md, .markdown, .txt or .json."
    ),
)
async def site_map(
    url: str,
    search: str | None = None,
    limit: Annotated[int, Field(ge=1, le=50_000)] = 500,
    save_to: str | None = None,
) -> Reply:
    call = current.get()
    request = MapRequest(cwd=call.body.cwd, url=url, search=search, limit=limit)
    roots = (
        allowed_roots(request.cwd, call.reads.service.gate.settings) if save_to is not None else ()
    )
    target = (
        await asyncio.to_thread(preflight_mcp_output, request.cwd, save_to, roots)
        if save_to is not None
        else None
    )
    report = await call.reads.site_map_report(request, call.request)

    def render() -> str:
        urls = report.urls
        if call.body.json_output:
            return _URLS.dump_json(urls).decode()
        if target is None:
            saved = save_map(urls, request.url) if len(urls) > MAP_INLINE else None
        else:
            saved = write_confined(target, "\n".join(urls) + "\n", roots, follow_file=False)
        reply = render_map(urls, saved=saved, report=report)
        return f"URL: {request.url}\n{reply}" if request.url != url else reply

    return await call.finish(render)


@tool(
    description=(
        "Crawl a public site into Markdown files, respecting robots.txt. Without include it "
        "stays in the start URL's folder (after redirects); include globs match paths, "
        '["/*"] is the whole site. Long runs return a job id.'
    ),
)
async def crawl(
    url: str,
    out_dir: str,
    limit: Annotated[int, Field(ge=1, le=500)] = 25,
    max_depth: Annotated[int, Field(ge=0, le=10)] = 2,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> Reply:
    call = current.get()
    request = await asyncio.to_thread(
        CrawlRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        url=url,
        out_dir=out_dir,
        overwrite=call.body.overwrite,
        options=CrawlOptions(
            limit=limit,
            max_depth=max_depth,
            include=tuple(include or ()),
            exclude=tuple(exclude or ()),
        ),
    )
    report = await call.reads.crawl_report(request, call.request)
    reply = await _crawl_reply(report)
    if request.url != url:
        return reply.model_copy(update={"text": f"URL: {request.url}\n{reply.text}"})
    return reply


@tool(
    description="Read progress or the final file index for a crawl job returned by crawl.",
)
async def crawl_status(job_id: str) -> Reply:
    call = current.get()
    _job_path(job_id)
    return await _crawl_reply(await call.reads.job_report(job_id))


@tool(
    description=(
        "Releases of a library since a date, newest first, with the project's own release "
        "notes from its package registry and GitHub releases. Call it before using or "
        "upgrading a library, with since set to your training cutoff, to learn what changed "
        "after it: new versions, breaking changes, removals and deprecations. target is "
        "pypi:<name>, npm:<name>, github:<owner>/<repo> or a PyPI, npm or GitHub project URL, "
        "or python, node, go, rust, postgresql, kubernetes, php or ruby for its latest release "
        "from the project's own release data; since is YYYY-MM-DD (without it: the current "
        "and previous release only); max_chars (1,500-30,000) bounds the whole reply."
    ),
)
async def changes(
    target: str,
    since: str | None = None,
    max_chars: Annotated[int, Field(ge=MIN_MAX_CHARS, le=MAX_MAX_CHARS)] = CHANGES_MAX_CHARS,
) -> Reply:
    call = current.get()
    if (key := runtime_name(target)) is not None:
        found = await call.reads.runtime(key, call.request)
        return await call.model_reply(
            found, lambda: render_runtime(found), failed=bool(found.error)
        )
    # Without since, the latest release only: the notes come with a since (latest.py).
    brief = since is None or since.strip().casefold() in {"", "latest"}
    request = ChangesRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        target=parse_target(target),
        since=parse_since(None if brief else since, date.today()),
    )
    report = await call.reads.changes(request, call.request)
    return await call.model_reply(
        report,
        (lambda: render_latest(report)) if brief else (lambda: render_changes(report, max_chars)),
        failed=bool(report.error),
    )
