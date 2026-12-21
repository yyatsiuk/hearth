"""Contracts shared by the engine, the daemon and every client.

These types are the boundary between the two build tracks (engine, service). Change them
only together with docs/DESIGN.md.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PositiveInt

Status = Literal[
    "ok",
    "blocked",
    "login_wall",
    "consent_wall",
    "not_found",
    "unsupported",
    "error",
]
ContentType = Literal["html", "pdf", "text", "json", "xml", "adapter", "video", "office"]
Tier = Literal[
    "cache",
    "adapter",
    "video",
    "direct",
    "browser",
    "browser_recovery",
    "browser_http",
    "connected_browser",
    "fallback",
]
BrowserChoice = Literal["auto", "public", "connected"]
Mode = Literal["main", "full"]
SearchStatus = Literal["error", "empty", "degraded", "ok"]
TimeRange = Literal["day", "week", "month", "year"]


_LANGUAGE_CODE = re.compile(r"(?:[a-z]{2,3}(?:-[A-Za-z]{2})?|auto)")


def _language_code(value: object) -> object:
    # "UK" and " uk " mean "uk"; the region keeps its case ("pt-BR"); "" is no language.
    if not isinstance(value, str):
        return value
    language, dash, region = value.strip().partition("-")
    code = language.lower() + dash + region
    if code and not _LANGUAGE_CODE.fullmatch(code):
        raise ValueError('a language is a code such as "uk" or "de-DE", or "all"')
    return code or None


# SearXNG's `language` ("uk", "de-DE", "all"). SearXNG refuses any other value, and that
# failed every engine of the search. What each engine does with it: docs/DESIGN.md section 10.
# The check is in the validator and not a schema `pattern`: in the tool list a pattern cost
# about 60 input tokens a turn for each tool with `lang` (measured 2026-11-30).
Language = Annotated[str | None, BeforeValidator(_language_code)]


class Frozen(BaseModel):
    """Base for immutable value objects."""

    model_config = ConfigDict(frozen=True, extra="forbid")


# Leave delivery time inside the shortest configured client tool limit (150 s).
READ_WALL_S = 120


class ScrapeOptions(Frozen):
    mode: Mode = "main"
    fresh: bool = False
    max_age_s: int | None = Field(default=None, ge=0)
    wait_for: str | None = None
    # None preserves a 30-second ordinary read with bounded recovery extensions.
    # An explicit value remains a hard cap, including an explicit 30 seconds.
    timeout_s: float | None = Field(default=None, gt=0, le=READ_WALL_S)
    include_links: bool = True
    include_images: bool = False
    # Save the page top and its visuals as PNG files for agents that can view images.
    screenshots: bool = False
    fallback: bool | None = None
    browser_recovery: bool | None = None
    browser_http: bool | None = None
    # PDF only: the 1-based page to start reading at; long PDFs are read a window at a time.
    first_page: int = Field(default=1, ge=1)

    @property
    def budget_s(self) -> float:
        return self.timeout_s if self.timeout_s is not None else 30.0


class BlockInfo(Frozen):
    """Why a page could not be read, and what to do instead."""

    kind: str
    evidence: str
    suggestion: str


class DocStats(Frozen):
    words: int = 0
    chars: int = 0
    links: int = 0
    headings: int = 0
    code_blocks: int = 0
    tables: int = 0
    pages: int | None = None


class BrowserTimings(Frozen):
    navigation_ms: int | None = Field(default=None, ge=0)
    settle_ms: int | None = Field(default=None, ge=0)
    scroll_ms: int | None = Field(default=None, ge=0)
    snapshot_ms: int | None = Field(default=None, ge=0)
    extraction_ms: int | None = Field(default=None, ge=0)


class Diagnostics(BrowserTimings):
    egress: str = "direct"
    egress_routes: tuple[str, ...] = ()
    total_ms: int = 0
    attempts: int = 1
    main_confidence: float | None = None
    removed_blocks: int | None = None
    closed_child_targets: int = Field(default=0, ge=0)
    connected_ip_version: Literal[4, 6] | None = None
    warnings: tuple[str, ...] = ()


class Document(Frozen):
    """The result of one scrape. Expected failures are values, not exceptions."""

    url: str
    final_url: str
    status: Status
    http_status: int | None = None
    title: str | None = None
    markdown: str = ""
    content_type: ContentType = "html"
    tier: Tier = "browser"
    block: BlockInfo | None = None
    error: str | None = None
    saved_path: str | None = None
    # Every absolute http(s) link on the page (not only the main content), for map and
    # crawl. Never rendered to an agent.
    links: tuple[str, ...] = ()
    meta: dict[str, str] = Field(default_factory=dict)
    stats: DocStats = Field(default_factory=DocStats)
    diagnostics: Diagnostics = Field(default_factory=Diagnostics)
    fetched_at: datetime
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class SearchOptions(Frozen):
    max_results: int = Field(default=10, ge=1, le=50)
    time_range: TimeRange | None = None
    site: str | None = None
    lang: Language = None
    categories: str | None = None
    engines: str | None = None
    scrape_top: int = Field(default=0, ge=0, le=5)
    max_chars_each: int = Field(default=6000, ge=500)
    # The paid fallback for the `scrape_top` reads, as `ScrapeOptions.fallback`: None keeps
    # the config's `[fallback.firecrawl] enabled`, False refuses it.
    fallback: bool | None = None
    # Read the first results and order them by what the pages say; slower.
    deep: bool = False


class PageRead(Frozen):
    """What a deep search found when it read a result's page."""

    status: Status
    # The kind of block or error when the page could not be read.
    reason: str | None = None
    words: int = 0


class SearchResult(Frozen):
    title: str
    url: str
    snippet: str = ""
    published: str | None = None
    engines: tuple[str, ...] = ()
    # Raw daemon clients reject unknown fields. The CLI JSON and the cache opt in below.
    engine_ranks: dict[str, PositiveInt] = Field(default_factory=dict, exclude=True)
    # The date a search engine attached, kept only while a time window is applied. Never a
    # page date; the reply shows it, labelled, on a result whose page date is unconfirmed.
    engine_date: str | None = Field(default=None, exclude=True)
    score: float | None = None
    document: Document | None = None
    # Set by a deep search for the results it read.
    page: PageRead | None = None
    # A replacement listing that used the remaining read time. The final attachment
    # step must not start a fresh read after the date check has finished.
    full_read_deferred: bool = Field(default=False, exclude=True)


class EngineHealth(Frozen):
    name: str
    ok: bool
    reason: str | None = None


class SearchResponse(Frozen):
    query: str
    results: tuple[SearchResult, ...] = ()
    engines: tuple[EngineHealth, ...] = ()
    warnings: tuple[str, ...] = ()
    cached: bool = False
    # Request context, restored by the receiver of a raw reply. Old clients validate
    # the wire format with extra="forbid", so keep it out of JSON and the cache.
    requested_results: int | None = Field(default=None, exclude=True)
    # Count the shown date groups after a publisher record can replace an engine result.
    # Window, UTC check day, date drops and the original warning position.
    window_check: tuple[TimeRange, date, int, int] | None = Field(default=None, exclude=True)
    # Rendered by the daemon, separate from outcomes of engines actually asked.
    disabled_engines: tuple[str, ...] = Field(default=(), exclude=True)
    # Produced by an individual engine search; shown only if the final answer needs them.
    topic_notes: tuple[str, ...] = Field(default=(), exclude=True)
    # The installed daemon renders the error. Legacy raw clients still get it in warnings.
    error: str | None = Field(default=None, exclude=True)

    def for_limit(self, limit: int) -> SearchResponse:
        return self.model_copy(update={"requested_results": limit})

    def with_engine_ranks(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        for row, result in zip(data["results"], self.results, strict=True):
            row["engine_ranks"] = dict(result.engine_ranks)
        return data

    @property
    def failed(self) -> bool:
        # An independent publisher record can still answer when the backend is down.
        return not self.results and self.error is not None


class CrawlOptions(Frozen):
    limit: int = Field(default=25, ge=1, le=500)
    max_depth: int = Field(default=2, ge=0, le=10)
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    respect_robots: bool = True


class CrawlPage(Frozen):
    url: str  # the page that was read: where its redirects ended
    status: Status
    title: str | None = None
    words: int = 0
    file: str | None = None
    warnings: tuple[str, ...] = ()
    requested: str | None = None  # the address the crawl asked for, when the read ended elsewhere


class CrawlResult(Frozen):
    job_id: str
    done: bool
    root: str
    out_dir: str
    pages: tuple[CrawlPage, ...] = ()
    queued: int = 0
    failure: Document | None = None


class CrawlReport(Frozen):
    """`crawl` with the folder it kept to: a new model for `/v1/crawl/report` and
    `/v1/jobs/{id}/report`; `/v1/crawl` and `/v1/jobs/{id}` still return `CrawlResult`."""

    result: CrawlResult
    scope: str = ""  # the folder the crawl kept to; "" while unknown or when include chose
    outside: int = 0  # distinct same-site links seen and not followed for being outside it


class MapReport(Frozen):
    """`map` with what discovery read: a new model for `/v1/map/report`; `/v1/map` is unchanged."""

    urls: tuple[str, ...]
    total: int  # URLs found that match `search`, before `limit`
    scope: str  # the asked directory; its URLs are listed first
    in_scope: int  # of `total`, under `scope`
    notes: tuple[str, ...] = ()  # sitemaps cut at a cap, sitemaps not read, where URLs came from
