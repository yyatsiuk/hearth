"""Shared rendering primitives for public API documents."""

from __future__ import annotations

from datetime import UTC, datetime

from hearth.engine.adapters.source import clean_markdown, close_fences
from hearth.engine.document.assemble import stats
from hearth.models import Diagnostics, Document, ScrapeOptions


def timestamp(value: float | str | None) -> str:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC).isoformat()
    return value or "time unavailable"


def attribution(author: str | None, score: int | None, created: float | str | None) -> str:
    value = score if score is not None else "unavailable"
    return f"**{author or '[deleted]'}** · score {value} · {timestamp(created)}"


def nested_comment(header: str, body: str, depth: int) -> str:
    indent = "  " * depth
    return (
        indent
        + "- "
        + header
        + "\n"
        + "\n".join(indent + "  " + line for line in body.splitlines())
    )


def document(
    url: str,
    title: str,
    markdown: str,
    options: ScrapeOptions,
    warnings: tuple[str, ...] = (),
    *,
    base_url: str | None = None,
    created: float | str | None = None,
) -> Document:
    markdown, links = clean_markdown(close_fences(markdown), base_url or url, options)
    return Document(
        url=url,
        final_url=url,
        title=title,
        status="ok",
        content_type="adapter",
        tier="adapter",
        markdown=markdown.strip(),
        meta={"published_time": timestamp(created)} if created is not None else {},
        links=links,
        stats=stats(markdown, links),
        diagnostics=Diagnostics(warnings=warnings),
        fetched_at=datetime.now(UTC),
    )
