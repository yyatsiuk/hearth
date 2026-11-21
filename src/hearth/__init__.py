"""hearth: a local web reader and search tool for coding and research agents."""

from hearth.models import (
    BlockInfo,
    CrawlOptions,
    CrawlPage,
    CrawlResult,
    Diagnostics,
    DocStats,
    Document,
    EngineHealth,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)

__version__ = "0.1.0"

__all__ = [
    "BlockInfo",
    "CrawlOptions",
    "CrawlPage",
    "CrawlResult",
    "Diagnostics",
    "DocStats",
    "Document",
    "EngineHealth",
    "ScrapeOptions",
    "SearchOptions",
    "SearchResponse",
    "SearchResult",
    "__version__",
]
