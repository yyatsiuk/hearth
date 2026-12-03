"""HTML inside README Markdown, as Markdown.

READMEs from GitHub, PyPI, npm and Hugging Face open with raw HTML: a centred logo, a row
of badges, a `<p align="center">` tagline. A rendered page shows only its text; the
Markdown handed to an agent carried the tags (48-90% of the first 1,500 characters of the
fastapi, httpx, typer, polars, transformers and black descriptions on PyPI, 2026-11-19).

Every HTML block and inline tag outside code becomes Markdown; the Markdown around it,
fenced and indented code and inline code stay exactly as they are. HTML blocks follow
CommonMark's rules (a block tag starts one that runs to the next blank line), so the
Markdown between `<div align="center">` and `</div>` lines stays Markdown. Images become
Markdown images and the adapters' image rule (`source.py`) decides which stay. With
images off, an image inside a link or a heading is a badge or a logo and goes here, so
that no empty heading or link is left behind. `<details>` keeps its content, with the
summary as a bold line.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator

from hearth.engine.adapters.common import html_tree
from hearth.engine.content import ContentNode, ContentTree
from hearth.engine.extract.markdown import render_marked_inline, to_markdown
from hearth.engine.extract.markdown_math import is_math_node, tex
from hearth.engine.extract.markdown_scripts import SCRIPT_TAGS, mark_scripts
from hearth.models import ScrapeOptions

# CommonMark 0.31 HTML block start condition 6.
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "base", "basefont", "blockquote", "body", "caption",
        "center", "col", "colgroup", "dd", "details", "dialog", "dir", "div", "dl", "dt",
        "fieldset", "figcaption", "figure", "footer", "form", "frame", "frameset", "h1", "h2",
        "h3", "h4", "h5", "h6", "head", "header", "hr", "html", "iframe", "legend", "li", "link",
        "main", "menu", "menuitem", "nav", "noframes", "ol", "optgroup", "option", "p", "param",
        "search", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "title",
        "tr", "track", "ul",
    }
)  # fmt: skip
_RAW_START = re.compile(r"^ {0,3}<(script|pre|style|textarea)(?=[\s>]|$)", re.I)
_RAW_END = re.compile(r"</(?:script|pre|style|textarea)\s*>", re.I)
_COMMENT_START = re.compile(r"^ {0,3}<!--")
_BLOCK_START = re.compile(r"^ {0,3}</?([A-Za-z][A-Za-z0-9-]*)(?=[\s/>]|$)")
_ATTRIBUTE = r"""\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?"""
# Condition 7: one complete tag alone on its line; it cannot interrupt a paragraph.
_TAG_LINE = re.compile(
    rf"^ {{0,3}}(?:<[A-Za-z][A-Za-z0-9-]*(?:{_ATTRIBUTE})*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>)\s*$"
)
_FENCE = re.compile(r"^(?:[ \t]*> ?)*[ \t]*(`{3,}|~{3,})(.*)$")
_INDENTED = re.compile(r"^(?: {4}|\t)")
_TAG = re.compile(
    rf"<!--.*?-->|<(/?)([A-Za-z][A-Za-z0-9-]*)((?:{_ATTRIBUTE})*)\s*(/?)>",
    re.S,
)
_ATTRIBUTES = re.compile(r"""([A-Za-z_:][\w.:-]*)\s*=\s*("[^"]*"|'[^']*'|[^\s"'=<>`]+)""")
# Code spans are set aside behind private-use characters while tags are converted.
_MASK_OPEN, _MASK_CLOSE = "\ue000", "\ue001"
_MASKED = re.compile("\ue000([0-9]{1,9})\ue001")
_CODE_SPAN = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)", re.S)
_EMPHASIS = {"b": "**", "strong": "**", "i": "*", "em": "*", "s": "~~", "del": "~~"}
_EMPHASIS |= {"strike": "~~", "code": "`", "kbd": "`", "samp": "`", "tt": "`"}
# Elements kept even when empty: a table cell holds its column, a rule is its own content.
_STRUCTURAL = frozenset({"#text", "br", "hr", "img", "td", "th", "input"})
# Rendered size given to every image: the adapters' Markdown rule, not size, decides.
_ANY_SIZE = "1000"


def readme_markdown(markdown: str, base: str, *, include_images: bool) -> str:
    """`markdown` with its HTML as Markdown; code and the Markdown itself unchanged."""
    lines = markdown.splitlines()
    output: list[str] = []
    paragraph: list[str] = []
    fence = ""
    i = 0

    def flush() -> None:
        if paragraph:
            output.append(_inline("\n".join(paragraph), include_images, base))
            paragraph.clear()

    while i < len(lines):
        line = lines[i]
        opening = _FENCE.match(line)
        if fence or opening:
            flush()
            fence = _fence_state(fence, opening)
            output.append(line)
            i += 1
            continue
        end = _html_block_end(lines, i, in_paragraph=bool(paragraph))
        if end is not None:
            flush()
            block = _html_block("\n".join(lines[i:end]), base, include_images)
            output.extend(("", block, "") if block else ())
            i = end
            continue
        if not line.strip() or (_INDENTED.match(line) and not paragraph):
            # Blank lines end a paragraph; an indented line after one is code.
            flush()
            output.append(line)
        else:
            paragraph.append(line)
        i += 1
    flush()
    text = _collapse_blank_lines("\n".join(output)).strip("\n")
    return text + "\n" if markdown.endswith("\n") and text else text


def _fence_state(fence: str, match: re.Match[str] | None) -> str:
    if match is None:
        return fence
    run, tail = match[1], match[2]
    if not fence:
        # A backtick fence's info string cannot contain a backtick.
        return run if not (run[0] == "`" and "`" in tail) else ""
    closes = run[0] == fence[0] and len(run) >= len(fence) and not tail.strip()
    return "" if closes else fence


def _html_block_end(lines: list[str], start: int, *, in_paragraph: bool) -> int | None:
    """The line after the HTML block starting at `start`, or None when none starts there."""
    line = lines[start]
    if _RAW_START.match(line):
        return _through(lines, start, _RAW_END.search)
    if _COMMENT_START.match(line):
        return _through(lines, start, lambda text: "-->" in text or None)
    tag = _BLOCK_START.match(line)
    starts = (tag is not None and tag[1].lower() in _BLOCK_TAGS) or (
        not in_paragraph and _TAG_LINE.match(line) is not None
    )
    if not starts:
        return None
    end = start + 1
    while end < len(lines) and lines[end].strip():
        end += 1
    return end


def _through(lines: list[str], start: int, closes: Callable[[str], object]) -> int:
    for index in range(start, len(lines)):
        if closes(lines[index]):
            return index + 1
    return len(lines)


def _html_block(text: str, base: str, include_images: bool) -> str:
    tree = html_tree(text, base)
    root = _prepare(tree.root, include_images, hidden=False)
    if root is None:
        return ""
    # Images are emitted as Markdown images; `include_images` already removed badges.
    options = ScrapeOptions(include_images=True)
    return to_markdown(ContentTree(root, base), options).strip()


def _prepare(node: ContentNode, include_images: bool, *, hidden: bool) -> ContentNode | None:
    """Badges and logos out (images off), details as text, empty elements dropped.

    `hidden` marks the inside of a link or a heading, where an image is a badge or a logo.
    """
    tag = node.tag
    if tag == "img":
        if hidden and not include_images:
            return None
        return ContentNode(
            "img",
            attrs={**node.attrs, "rendered-width": _ANY_SIZE, "rendered-height": _ANY_SIZE},
        )
    if tag == "source":
        return None
    hidden = hidden or tag == "a" or re.fullmatch(r"h[1-6]", tag) is not None
    children = tuple(
        kept
        for child in node.children
        if (kept := _prepare(child, include_images, hidden=hidden)) is not None
    )
    if tag == "summary":
        node = ContentNode("p", children=(ContentNode("strong", children=children),))
    elif tag == "details":
        node = ContentNode("div", children=children)
    else:
        node = ContentNode(tag, node.text, children, node.attrs)
    if tag in _STRUCTURAL or _has_content(node) or (is_math_node(node) and tex(node)):
        return node
    return None


def _has_content(node: ContentNode) -> bool:
    # A table row whose cells are all empty was a row of removed logos.
    if node.text.strip() or node.tag in {"img", "hr"}:
        return True
    return any(_has_content(child) for child in node.children)


def _mask_code(text: str) -> tuple[str, list[str]]:
    spans: list[str] = []

    def keep(match: re.Match[str]) -> str:
        spans.append(match[0])
        return f"{_MASK_OPEN}{len(spans) - 1}{_MASK_CLOSE}"

    return _CODE_SPAN.sub(keep, text), spans


def _unmask(text: str, spans: list[str]) -> str:
    return _MASKED.sub(lambda m: spans[i] if (i := int(m[1])) < len(spans) else m[0], text)


def _math_fragments(text: str) -> Iterator[tuple[int, int]]:
    """Offsets of complete outer scripts or math objects; ordinary markup stays in place."""
    tag = ""
    depth = start = 0
    for match in _TAG.finditer(text):
        if match[2] is None:
            continue
        name = match[2].lower()
        if (
            not tag
            and not match[1]
            and (
                name in SCRIPT_TAGS or is_math_node(ContentNode(name, attrs=_attributes(match[3])))
            )
        ):
            start, tag = match.start(), name
        if name != tag:
            continue
        depth += -1 if match[1] else (0 if match[4] else 1)
        if depth == 0:
            yield start, match.end()
            tag = ""
    if tag:
        yield start, len(text)


# Paired Markdown emphasis around a price or variable changes its styling, not its base.
_EMPHASIZED = re.compile(r"(?<!\\)(\*{1,3}|_{1,3})([^\s*_](?:[^*_\n]*?[^\s*_])?)\1")


def _marked_fragments(node: ContentNode, tree: ContentTree) -> Iterator[tuple[int, str]]:
    if match := _MASKED.fullmatch(node.attrs.get("data-hearth-fragment", "")):
        yield int(match[1]), render_marked_inline(node, tree)
    else:
        for child in node.children:
            yield from _marked_fragments(child, tree)


def _inline_math_tags(text: str, spans: list[str], base: str) -> str:
    fragments = list(_math_fragments(text))
    if not fragments:
        return text

    # Classify each fragment inside the complete paragraph: the anchor's whole label,
    # the language of a parent, and operators on either side can decide its meaning.
    # Only the marked fragments' renderings are copied back into the original Markdown.
    context = []
    position = 0
    for i, (start, end) in enumerate(fragments):
        context.append(_EMPHASIZED.sub(r"\2", text[position:start]))
        context.append(
            f'<span data-hearth-fragment="{_MASK_OPEN}{i}{_MASK_CLOSE}">{text[start:end]}</span>'
        )
        position = end
    context.append(_EMPHASIZED.sub(r"\2", text[position:]))
    tree = html_tree("".join(context), base)
    rendered = dict(_marked_fragments(mark_scripts(tree.root), tree))

    parts = []
    position = 0
    for i, (start, end) in enumerate(fragments):
        parts.append(text[position:start])
        # Malformed outer HTML or the parser's depth cap can hide a marker.
        part = rendered[i] if i in rendered else to_markdown(html_tree(text[start:end], base))
        parts.append(f"{_MASK_OPEN}{len(spans)}{_MASK_CLOSE}")
        spans.append(_unmask(part, spans))
        position = end
    return "".join((*parts, text[position:]))


def _inline(text: str, include_images: bool, base: str) -> str:
    """Inline HTML in a Markdown paragraph as Markdown; the Markdown and code spans unchanged."""
    if "<" not in text:
        return text
    decoded = html.unescape(text)
    if _MASK_OPEN in decoded or _MASK_CLOSE in decoded:
        # No tag to convert; or the text itself holds the marks code is set aside behind
        # (private-use characters), and is then left exactly as it is.
        return text
    masked, spans = _mask_code(text)
    masked = _inline_math_tags(masked, spans, base)
    result: list[str] = []
    links: list[tuple[str | None, int]] = []
    position = 0
    for match in _TAG.finditer(masked):
        result.append(masked[position : match.start()])
        position = match.end()
        if match[0].startswith("<!--"):
            continue
        closing, tag, attributes = bool(match[1]), match[2].lower(), _attributes(match[3])
        if tag == "a":
            _link(result, links, None if closing else attributes)
        elif tag == "img" and not closing:
            inside_link = any(href for href, _ in links)
            if include_images or not inside_link:
                result.append(_image(attributes))
        elif tag == "br":
            line = masked[masked.rfind("\n", 0, match.start()) + 1 : match.start()]
            # A table row is one line; elsewhere a break starts a new line.
            result.append(" " if line.lstrip().startswith("|") else "\n")
        elif tag in _EMPHASIS:
            result.append(_EMPHASIS[tag])
    result.append(masked[position:])
    while links:
        # An unclosed link is no link: its text stays, its bracket goes.
        href, start = links.pop()
        if href:
            result[start] = ""
    return _unmask("".join(result), spans)


def _attributes(source: str) -> dict[str, str]:
    return {
        name.lower(): html.unescape(value.strip("\"'"))
        for name, value in _ATTRIBUTES.findall(source)
    }


def _link(
    result: list[str], links: list[tuple[str | None, int]], opening: dict[str, str] | None
) -> None:
    if opening is not None:
        href = opening.get("href") or None
        links.append((href, len(result)))
        if href:
            result.append("[")
        return
    if not links:
        return
    href, start = links.pop()
    if not href:
        return
    label = "".join(result[start + 1 :])
    if label.strip():
        result.append(f"]({href.replace('(', '%28').replace(')', '%29')})")
    else:
        # An empty label was a badge or a logo: the link goes with it.
        del result[start:]


def _image(attributes: dict[str, str]) -> str:
    alt = " ".join(attributes.get("alt", "").split())
    source = attributes.get("src", "")
    if not alt or not source:
        return ""
    alt = re.sub(r"([\[\]\\])", r"\\\1", alt)
    return f"![{alt}]({source.replace('(', '%28').replace(')', '%29')})"


def _collapse_blank_lines(text: str) -> str:
    lines: list[str] = []
    fence = ""
    for line in text.split("\n"):
        fence = _fence_state(fence, _FENCE.match(line))
        if not fence and not line.strip() and lines and not lines[-1].strip():
            continue
        lines.append(line)
    return "\n".join(lines)
