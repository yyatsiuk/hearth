"""Parse public HTML fragments into content values and Markdown."""

from __future__ import annotations

from dataclasses import replace
from html.parser import HTMLParser

from hearth.engine.content import ContentNode, ContentTree
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.extract.markdown_headings import document_page, heading_fragment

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


def html_fragment(text: str) -> tuple[ContentNode, ...]:
    """The top-level nodes of an HTML fragment, with active content dropped (no heading rewrite)."""
    parser = _Fragment()
    parser.feed(text)
    parser.close()
    return parser.tree("").root.children


def html_markdown(text: str, base: str) -> str:
    return to_markdown(html_tree(text, base))
