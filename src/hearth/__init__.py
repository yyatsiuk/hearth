"""hearth: a local web reader and search tool for coding and research agents."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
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

__version__ = "0.1.1"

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


if not TYPE_CHECKING:
    # The contracts load on first use: `hearth mcp` answers its opening before pydantic loads.
    def __getattr__(name: str) -> object:
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        from hearth import models  # noqa: PLC0415

        return getattr(models, name)
