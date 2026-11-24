"""Turn "mirror these docs" into a crawl into a fresh generation of the library."""

from __future__ import annotations

from hearth.config import paths
from hearth.daemon.schemas import CrawlRequest
from hearth.engine.urls import with_https
from hearth.library.layout import generation_dir, include_for, write_meta
from hearth.models import CrawlOptions


def add_request(url: str, limit: int, max_depth: int, *, cwd: str, source: str) -> CrawlRequest:
    url = with_https(url)
    directory = generation_dir(paths().library, url)
    write_meta(directory, url, limit, max_depth)
    return CrawlRequest(
        cwd=cwd,
        source="mcp" if source == "mcp" else "cli",
        url=url,
        out_dir=str(directory),
        options=CrawlOptions(limit=limit, max_depth=max_depth, include=include_for(url)),
    )
