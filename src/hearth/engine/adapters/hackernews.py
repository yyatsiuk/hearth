"""Hacker News public Algolia item tree: https://hn.algolia.com/api."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict

from hearth.engine.adapters.common import attribution, document, nested_comment
from hearth.engine.html import html_markdown
from hearth.models import Document, ScrapeOptions


class _Item(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    title: str | None = None
    text: str | None = None
    author: str | None = None
    points: int | None = None
    created_at: str | None = None
    url: str | None = None
    children: tuple[_Item, ...] = ()


def endpoint(url: str) -> str | None:
    parts = urlsplit(url)
    identifier = parse_qs(parts.query).get("id", [""])[0]
    if parts.hostname == "news.ycombinator.com" and parts.path == "/item" and identifier.isdigit():
        return "https://hn.algolia.com/api/v1/items/" + identifier
    return None


def _comments(item: _Item, url: str, depth: int = 0) -> list[str]:
    result = []
    for child in item.children:
        body = html_markdown(child.text or "[deleted]", url)
        result.append(
            nested_comment(attribution(child.author, child.points, child.created_at), body, depth)
        )
        result.extend(_comments(child, url, depth + 1))
    return result


def parse(url: str, payload: object, options: ScrapeOptions) -> Document:
    item = _Item.model_validate(payload)
    title = item.title or f"Hacker News item {item.id}"
    sections = ["# " + title, attribution(item.author, item.points, item.created_at)]
    if item.url:
        sections.append(f"[Story link]({item.url})")
    sections.append(html_markdown(item.text or "", url))
    sections.extend(_comments(item, url))
    return document(url, title, "\n\n".join(sections), options, created=item.created_at)
