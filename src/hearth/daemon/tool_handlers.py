"""Installed definitions and implementation of the web-reading tools."""

import asyncio
from dataclasses import replace
from datetime import date
from typing import Annotated

from pydantic import Field, TypeAdapter
from starlette.responses import StreamingResponse

from hearth.availability_types import CarClass, Kind, Order
from hearth.changes.render import render_changes
from hearth.changes.target import DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS
from hearth.changes.target import MAX_MAX_CHARS, MIN_MAX_CHARS, parse_since, parse_target
from hearth.config import OutputSettings, Settings
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.daemon.client import _job_path
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.schemas import (
    BatchRequest,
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

try:
    _SETTINGS: Settings | None = Settings()
except (ValueError, OSError):
    # The stdio catalog must remain available even with a broken daemon configuration.
    _SETTINGS = None

DEFAULT_MAX_CHARS = (
    _SETTINGS.output.default_max_chars if _SETTINGS else OutputSettings().default_max_chars
)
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


@tool(
    description=(
        "Flight/calendar: airport codes, 1 adult. max_stops=0 nonstop. Calendar: Alaska lows. "
        "Compare matches one-way Google fares. Stays need checkout, max_price/night. "
        "Hotel: 'landmark, city'. Car: airport, local hours, adults=seats needed. "
        "Train: London-Paris GBP. Others USD. Limit 1-20."
    ),
)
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
) -> Reply:
    values = locals()
    from hearth.availability import Lookup, read_lookup, render_lookup  # noqa: PLC0415

    trip = Lookup.model_validate(values)
    call = current.get()
    if trip.unsupported:
        return Reply(text=trip.unsupported)
    doc, other = await read_lookup(call, trip, call.body.source)
    text = await asyncio.to_thread(render_lookup, trip, doc, other)
    return Reply(text=text, failed=not doc.ok or (other is not None and not other.ok))


@tool(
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
        "Read public URLs. Pass query for matching passages within max_chars_each per page. "
        "Repeated passages refer to the earlier URL. Keeps completed pages on timeout. "
        "Use out_dir to save the full pages."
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
        BatchRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        urls=tuple(urls),
        options=ScrapeOptions(fallback=fallback),
        out_dir=out_dir,
        overwrite=call.body.overwrite,
    )
    if call.request.headers.get("Accept") == BATCH_REPLY_MEDIA:
        from hearth.daemon.rendered_batch import stream_batch  # noqa: PLC0415 - execution only

        return await stream_batch(call, request, max_chars_each, query)
    docs = await call.reads.batch(request, call.request)
    text = await asyncio.to_thread(render_batch, docs, max_chars_each, query)
    return Reply(text=text, failed=any(not doc.ok for doc in docs))


@tool(
    description=(
        "Discover public URLs with search-engine health. An explicit comparison of three "
        "named items can search each separately. deep=true reads the first results to order "
        "them, marks unreadable pages and adds short matching page passages and available "
        "publication dates. Allow about 10 seconds more. scrape_top returns longer passages "
        "within max_chars_each (default 6,000); scrape a result to read all of it."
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
        ),
    )
    response = await call.search(request)
    return await call.model_reply(response, lambda: render_search(response, max_chars_each))


@tool(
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
        "of pages you already have instead of searching. In any-site mode, named pages may be "
        "read through the owner's browser. Use search to list URLs and scrape to read one page "
        "in full."
    ),
)
async def evidence(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    question: Annotated[str, Field(min_length=1, max_length=4096)],
    max_chars: Annotated[int, Field(ge=1000, le=30_000)] = 4000,
    pages: Annotated[int, Field(ge=1, le=5)] = 5,
    wait_s: Annotated[float, Field(ge=1, le=30)] = 6,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: str | None = None,
    urls: Annotated[list[str], Field(min_length=1, max_length=5)] | None = None,
) -> Reply:
    from hearth.evidence_client import answer, answer_pages  # noqa: PLC0415 - execution only

    call = current.get()
    request = SearchRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        query=question,
        options=SearchOptions(time_range=time_range, site=site, lang=lang),
    )
    if urls:
        text = await answer_pages(
            replace(call, named_pages=True),
            request,
            tuple(urls),
            wait_s=wait_s,
            max_chars=max_chars,
        )
    else:
        text = await answer(call, request, pages=pages, wait_s=wait_s, max_chars=max_chars)
    return Reply(text=text)


@tool(
    description=(
        "Search 1-10 queries concurrently with individual engine health. deep=true reads "
        "the first results of each query before ordering them (slower; see search). "
        "scrape_top shows passages for each search query within max_chars_each "
        "characters."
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
            saved = save_map(urls, url) if len(urls) > MAP_INLINE else None
        else:
            saved = write_confined(target, "\n".join(urls) + "\n", roots, follow_file=False)
        return render_map(urls, saved=saved, report=report)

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
    return await _crawl_reply(report)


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
        "pypi:<name>, npm:<name>, github:<owner>/<repo> or a PyPI, npm or GitHub project URL; "
        "since is YYYY-MM-DD (default: twelve months ago); max_chars (1,500-30,000) bounds "
        "the whole reply, which names any notes it had to cut."
    ),
)
async def changes(
    target: str,
    since: str | None = None,
    max_chars: Annotated[int, Field(ge=MIN_MAX_CHARS, le=MAX_MAX_CHARS)] = CHANGES_MAX_CHARS,
) -> Reply:
    call = current.get()
    request = ChangesRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        target=parse_target(target),
        since=parse_since(since, date.today()),
    )
    report = await call.reads.changes(request, call.request)
    return await call.model_reply(
        report, lambda: render_changes(report, max_chars), failed=bool(report.error)
    )
