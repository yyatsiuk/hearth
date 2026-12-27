"""Installed definitions and implementation of the web-reading tools."""

import asyncio
from dataclasses import replace
from datetime import date
from typing import Annotated

from pydantic import Field, TypeAdapter
from starlette.responses import StreamingResponse

from hearth.answers.records.runtime import runtime_name
from hearth.changes.latest import render_latest, render_runtime
from hearth.changes.render import render_changes
from hearth.changes.support import with_support_end
from hearth.changes.target import DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS
from hearth.changes.target import MAX_MAX_CHARS, MIN_MAX_CHARS, parse_since, parse_target
from hearth.config import OutputSettings, Settings
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.daemon.client import _job_path
from hearth.daemon.page_pictures import with_pictures
from hearth.daemon.tool_support import current
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    CrawlReport,
    Language,
    Mode,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    TimeRange,
)
from hearth.output.batch import MAX_CHARS_EACH
from hearth.output.files import write_confined
from hearth.output.paths import allowed_roots, preflight_mcp_output
from hearth.output.render import (
    CRAWL_INLINE,
    MAP_INLINE,
    render_batch,
    render_batch_search,
    render_crawl_report,
    render_document,
    render_map,
    render_outline_document,
    render_search,
    save_map,
)
from hearth.reading.continuation import paginating
from hearth.reading.focus import Export, exporting, focused, previewing, showing
from hearth.reading.page_pictures import FilePicture, PagePictures, holding, picturing
from hearth.search.batch_output import DEFAULT_CHARS, MAX_CHARS, MIN_CHARS
from hearth.search.output import render_search_json
from hearth.tools import tool
from hearth.tools.registration import ADDS, READS
from hearth.tools.reply import Reply
from hearth.tools.requests import (
    BatchRowRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
)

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
_URLS = TypeAdapter(tuple[str, ...])


async def _crawl_reply(report: CrawlReport) -> Reply:
    text = await asyncio.to_thread(render_crawl_report, report, inline=CRAWL_INLINE)
    return Reply(text=text, failed=bool(report.result.failure))


# The signed-in browser is opt-in (connected_browser.allow_mcp). An install without it does
# not pay for its instructions on every turn of every session.
_CONNECTED_BROWSER = (
    "browser='connected' reads an unprotected page or file in the owner's Chrome. "
    "Auto may use it for sign-in, previews and checks, or first where it recently "
    "resolved a check. Use browser='public' for public only."
    if _SETTINGS and _SETTINGS.connected_any_site.enabled and _SETTINGS.connected_mcp
    else (
        "browser='connected' explicitly uses the granted signed-in browser session. This "
        "experimental read is uncached. Default auto mode tries the public reader first. "
        "A login page at a configured login_fallback_origins site, or a visitor check at a "
        "connected_check_fallback site with a limits entry, can trigger one signed-in read. Use "
        "browser='public' for public-only reads. Inputs, editable drafts and frames "
        "are omitted; screenshots are unsupported. Page scripts run normally. "
        "Each offset re-reads the live page; save(url, path, browser='connected') keeps one copy."
    )
    if _SETTINGS and _SETTINGS.connected_mcp
    else "browser='connected' (a signed-in session) is switched off in this install."
)
# Evidence reads named pages in the user's browser only in any-site mode
# (daemon/evidence.py); other installs are not told about it on every turn.
_EVIDENCE_BROWSER = (
    " Named pages can use the owner's browser when any-site mode is enabled."
    if _SETTINGS and _SETTINGS.connected_any_site.enabled
    else ""
)


@tool(
    description=(
        "Fetch and read a web page or file by URL: pages with JavaScript rendered, PDFs, "
        "CSV/XLSX, Word, PowerPoint, RTF, OpenDocument, EPUB, notebooks, pictures, code and video "
        "transcripts. "
        "query selects passages (initially up to 4,600 chars), JSON/XML fields or a "
        "path ($.results[0]). For CSV/XLSX, pass row values and the exact column name "
        "(RTE 101 binds 101 to RTE). "
        "Use section for a heading, offset for paging or more rows (with query, from the text "
        "after it). "
        "fresh=true bypasses cache. mode='full' includes surrounding page content. "
        "images=true lists links. screenshots=true shows a PDF page (first_page) as a picture and "
        "saves a web page's visuals as files. fallback=false disables paid Firecrawl. "
        "browser_http=false forces HTML rendering. " + _CONNECTED_BROWSER
    ),
    annotations=READS,
    long_reply=True,
    cli_only=("save_to",),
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
    # A shown whole read of a data file over the inline cap answers with its columns and
    # first rows; offset cannot page a file that is not held whole (table_read.py).
    # A save of a data file writes its rows: every row, or every row the query matches. That
    # holds for a CSV or TSV read inline too (router.py `_project`), never the page text.
    export = (
        Export(query or "", "csv" if save_to.lower().endswith(".csv") else "text")
        if save_to and section is None
        else None
    )
    # A row query fills the max_chars the caller sets; unset, it keeps the compact table
    # reply and names the next rows and the save instead.
    rows_limit = max_chars if "max_chars" in call.body.arguments else None
    # How far into the document the reply reaches. A query, a section, a save and a JSON
    # reply take it whole.
    whole = query or section or save_to or call.body.json_output
    with (
        focused(
            query if not (save_to or section) else None,
            max_chars,
            start=offset or 0,
            rows=rows_limit,
        ),
        previewing(not (query or save_to or section)),
        exporting(export),
        showing(None if whole else (offset or 0) + max_chars),
        picturing(asked := PagePictures(first_page) if screenshots else None),
        holding(shown := FilePicture()),
    ):
        doc = await call.scrape(request)
    preview = doc.meta.get("table_preview") == "true"
    row_page = query is not None and doc.meta.get("table_lookup") == "true"
    paged = None if preview or row_page or not doc.ok else offset
    with (
        paginating(
            url,
            request.options,
            section=section,
            query=query,
            max_chars=rows_limit,
            browser=browser,
        ),
        picturing(asked),
    ):
        reply = await call.model_reply(
            doc,
            lambda: render_document(
                doc,
                rows_limit,
                paged,
                section,
                query=query,
                default_max_chars=max_chars,
                shorten_links=True,
            ),
            failed=not doc.ok,
        )
    return await with_pictures(call, asked, shown, doc, reply, timeout_s)


@tool(
    description=(
        "Map a long page before reading it: numbered headings with token sizes, in a few "
        "hundred tokens. Works on PDFs and video chapters. Set timeout_s for a longer read."
    ),
    annotations=READS,
)
async def outline(
    url: str,
    mode: Mode = "main",
    fresh: bool = False,
    section: str | None = None,
    first_page: Annotated[int, Field(ge=1)] = 1,
    timeout_s: Annotated[float | None, Field(gt=0, le=120)] = None,
) -> Reply:
    call = current.get()
    request = await asyncio.to_thread(
        ScrapeRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        url=url,
        options=ScrapeOptions(
            mode=mode,
            fresh=fresh,
            first_page=first_page,
            timeout_s=timeout_s,
            fallback=False if call.body.no_fallback else None,
        ),
    )
    doc = await call.scrape(request)
    browser = "public" if call.body.public_only else "auto"
    with paginating(url, request.options, section=section, browser=browser):
        return await call.model_reply(
            doc, lambda: render_outline_document(doc, section), failed=not doc.ok
        )


@tool(
    description=(
        "Read public URLs; a blocked page may get one read in the user's Chrome. "
        "Pass query for matching passages or CSV/XLSX rows within "
        "max_chars_each per page; the reply holds at most 60,000 characters."
    ),
    annotations=READS,
    long_reply=True,
    cli_only=("out_dir",),
)
async def batch_scrape(
    urls: Annotated[list[str], Field(min_length=1, max_length=100)],
    max_chars_each: Annotated[int, Field(ge=1, le=MAX_CHARS_EACH)] = 8000,
    out_dir: str | None = None,
    fallback: bool | None = None,
    query: str | None = None,
    fresh: bool = False,
) -> Reply | StreamingResponse:
    call = current.get()
    request = await asyncio.to_thread(
        BatchRowRequest,
        cwd=call.body.cwd,
        source=call.body.source,
        urls=tuple(urls),
        query=query,
        max_chars_each=max_chars_each,
        options=ScrapeOptions(fallback=fallback, fresh=fresh),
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
        "Find public URLs and snippets. Use evidence for a question. deep=true reads top "
        "pages for ranking, dates and short passages. scrape_top adds passages or matching "
        "CSV/XLSX rows (max_chars_each per page)."
    ),
    annotations=READS,
    long_reply=True,
)
async def search(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    query: str,
    max_results: Annotated[int, Field(ge=1, le=50)] = 10,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: Language = None,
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
    return await _search_reply(response, max_chars_each)


async def _search_reply(
    response: SearchResponse | tuple[SearchResponse, ...],
    max_chars_each: int,
    max_chars: int = DEFAULT_CHARS,
) -> Reply:
    body = current.get().body
    if body.json_output:
        text = await asyncio.to_thread(render_search_json, response)
    elif isinstance(response, SearchResponse):
        text = await asyncio.to_thread(render_search, response, max_chars_each)
    else:
        text = await asyncio.to_thread(render_batch_search, response, max_chars_each, max_chars)
    failed = (
        response.failed if isinstance(response, SearchResponse) else all(r.failed for r in response)
    )
    return Reply(text=text, failed=failed, tool_error=failed and body.source == "mcp")


@tool(
    description=(
        "Find citable passages for a question: searches, then reads the top pages. Pass "
        "urls to compare known sources without searching. Keep in question the named "
        "publisher, date and field, and for CSV/XLSX the row values and exact column name. "
        "Snippets can differ from pages; check dates. wait_s (default 6) runs after the "
        "search (with urls: after the request arrives). Unset, the reply may wait up to 6 s "
        "more for a top-three result still being read, and every named url is asked "
        "despite pacing; set, it is a hard limit." + _EVIDENCE_BROWSER
    ),
    annotations=READS,
    long_reply=True,
)
async def evidence(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    question: Annotated[str, Field(min_length=1, max_length=4096)],
    max_chars: Annotated[int, Field(ge=1000, le=30_000)] = 4000,
    pages: Annotated[int, Field(ge=1, le=5)] = 5,
    wait_s: Annotated[float | None, Field(ge=1, le=30)] = None,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: Language = None,
    urls: Annotated[list[str], Field(min_length=1, max_length=5)] | None = None,
) -> Reply:
    from hearth.answers.evidence.client import answer, answer_pages  # noqa: PLC0415 - execution only

    # Left unset, the window may stretch for the first results or named pages; set, it holds.
    default = wait_s is None

    call = current.get()
    request = SearchRequest(
        cwd=call.body.cwd,
        source=call.body.source,
        query=question,
        options=SearchOptions(time_range=time_range, site=site, lang=lang),
    )
    if urls:
        return await answer_pages(
            replace(call, named_question=question),
            request,
            tuple(urls),
            wait_s=ScrapeOptions().budget_s if wait_s is None else wait_s,
            max_chars=max_chars,
            named=default,
        )
    text = await answer(
        call,
        request,
        pages=pages,
        wait_s=DEFAULT_EVIDENCE_WAIT_S if wait_s is None else wait_s,
        max_chars=max_chars,
        extend=default,
    )
    return Reply(text=text)


@tool(
    description=(
        "Run several searches concurrently; deep, scrape_top and fallback work as in "
        "search, for each query. The queries share max_chars; what does not fit is named."
    ),
    annotations=READS,
    long_reply=True,
)
async def batch_search(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    queries: Annotated[list[str], Field(min_length=1, max_length=10)],
    max_results: Annotated[int, Field(ge=1, le=50)] = 10,
    time_range: TimeRange | None = None,
    site: str | None = None,
    lang: Language = None,
    categories: str | None = None,
    scrape_top: Annotated[int, Field(ge=0, le=5)] = 0,
    max_chars_each: Annotated[int, Field(ge=200, le=30_000)] = 6000,
    max_chars: Annotated[int, Field(ge=MIN_CHARS, le=MAX_CHARS)] = DEFAULT_CHARS,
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
    responses = await call.reads.batch_search(
        request, call.request, engine_ranks=call.body.json_output
    )
    return await _search_reply(responses, max_chars_each, max_chars)


@tool(
    name="map",
    description=(
        "List same-site URLs from sitemaps and the start page. "
        "More than 100 URLs come back as a summary with every URL written to a file. "
        "save_to takes a new .md, .markdown, .txt or .json path."
    ),
    annotations=ADDS,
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
        "stays in the start URL's folder; include globs match paths, "
        '["/*"] is the whole site.'
    ),
    annotations=ADDS,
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
    annotations=READS,
)
async def crawl_status(job_id: str) -> Reply:
    call = current.get()
    _job_path(job_id)
    return await _crawl_reply(await call.reads.job_report(job_id))


@tool(
    description=(
        "Releases of a library since a date, newest first, with notes. "
        "target is pypi:<name>, npm:<name>, github:<owner>/<repo> "
        "or a PyPI, npm or GitHub project URL, or python, node, go, rust, postgresql, "
        "kubernetes, php or ruby for its latest release; since is YYYY-MM-DD."
    ),
    annotations=READS,
    long_reply=True,
)
async def changes(
    target: str,
    since: str | None = None,
    max_chars: Annotated[int, Field(ge=MIN_MAX_CHARS, le=MAX_MAX_CHARS)] = CHANGES_MAX_CHARS,
) -> Reply:
    call = current.get()
    surface = call.body.source
    explicit_max = max_chars if "max_chars" in call.body.arguments else None
    brief = since is None or since.strip().casefold() in {"", "latest"}
    if (key := runtime_name(target)) is not None:
        ignored_since = None if brief else parse_since(since, date.today()).isoformat()
        found = await call.reads.runtime(key, call.request)
        return await call.model_reply(
            found,
            lambda: render_runtime(
                found, since=ignored_since, max_chars=explicit_max, source=surface
            ),
            failed=bool(found.error),
        )
    # Without since, the latest release only: the notes come with a since (latest.py).
    request = ChangesRequest(
        cwd=call.body.cwd,
        source=surface,
        target=parse_target(target),
        changelogs=not brief,
        since=parse_since(None if brief else since, date.today()),
    )
    report = await call.reads.changes(request, call.request)
    if (
        not brief
        and report.current
        and report.target.label.lower() == "github:kubernetes/kubernetes"
    ):
        report = await with_support_end(report, call.reads.service.engine)
    return await call.model_reply(
        report,
        (lambda: render_latest(report, max_chars=explicit_max, source=surface))
        if brief
        else (lambda: render_changes(report, max_chars, source=surface)),
        failed=bool(report.error),
    )
