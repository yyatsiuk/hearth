"""Shared rendering primitives for public API documents."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html.parser import HTMLParser

from hearth.engine.adapters.source import clean_markdown, close_fences
from hearth.engine.content import ContentNode, ContentTree
from hearth.engine.document.assemble import stats
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.extract.markdown_headings import document_page, heading_fragment
from hearth.models import Diagnostics, Document, ScrapeOptions

# HTML void elements: `<picture><source ...><img ...>` must not nest the image in the source.
_VOID = {
    "area",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
_DROP = {"script", "style", "template", "noscript", "iframe", "object"}


class _Fragment(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str], list[ContentNode]]] = [("div", {}, [])]
        self.dropped = 0
        self.flattened: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP:
            self.dropped += 1
        if self.dropped:
            return
        # HTML permits omitted </p>; HN emits repeated <p> without closing tags.
        if tag == "p" and not self.flattened:
            self.handle_endtag("p")
        if len(self.stack) >= 64 and tag not in _VOID:
            self.flattened.append(tag)
            if tag in {"p", "div", "li"}:
                self.stack[-1][2].append(ContentNode("br"))
            return
        attributes = {k: v or "" for k, v in attrs}
        if tag in _VOID:
            self.stack[-1][2].append(ContentNode(tag, attrs=attributes))
        else:
            self.stack.append((tag, attributes, []))

    def handle_endtag(self, tag: str) -> None:
        if self.dropped:
            if tag in _DROP:
                self.dropped -= 1
            return
        if self.flattened:
            if tag in self.flattened:
                while self.flattened.pop() != tag:
                    pass
                return
            self.flattened.clear()
        if any(entry[0] == tag for entry in self.stack[1:]):
            while len(self.stack) > 1:
                name, attrs, children = self.stack.pop()
                self.stack[-1][2].append(ContentNode(name, children=tuple(children), attrs=attrs))
                if name == tag:
                    break

    def handle_data(self, data: str) -> None:
        if not self.dropped:
            self.stack[-1][2].append(ContentNode("#text", text=data))

    def tree(self, base: str) -> ContentTree:
        self.dropped = 0
        while len(self.stack) > 1:
            self.handle_endtag(self.stack[-1][0])
        return ContentTree(ContentNode("div", children=tuple(self.stack[0][2])), base)


def html_tree(text: str, base: str) -> ContentTree:
    """An HTML fragment as content values, with active content dropped."""
    parser = _Fragment()
    parser.feed(text)
    parser.close()
    tree = parser.tree(base)
    return replace(tree, root=heading_fragment(tree.root, base, document_page(base)))


def html_markdown(text: str, base: str) -> str:
    return to_markdown(html_tree(text, base))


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
        links=links,
        stats=stats(markdown, links),
        diagnostics=Diagnostics(warnings=warnings),
        fetched_at=datetime.now(UTC),
    )
