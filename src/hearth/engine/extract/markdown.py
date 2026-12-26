"""Pure Markdown emission. Code whitespace is never globally normalised."""

import re
from collections.abc import Iterator
from dataclasses import replace

from hearth.engine.content import Block, ContentNode, ContentTree, Inline, plain
from hearth.engine.extract.code.diff import (
    code_heading_text,
    code_inline_text,
    extract_code,
    is_code_heading,
    is_section_list,
)
from hearth.engine.extract.data_dumps import mark_dumps
from hearth.engine.extract.definition_headings import definition_headings
from hearth.engine.extract.image_alts import (
    FIGURE_MIN,
    image_links,
    long_descriptions,
    named_pictures,
    numbered_photos,
    repeated_descriptions,
)
from hearth.engine.extract.list_entries import list_entries
from hearth.engine.extract.list_numbers import is_markdown_numbering, label, ordinals
from hearth.engine.extract.markdown_math import (
    equation_blocks,
    inline_math,
    is_equation_table,
    is_math_node,
    tex,
)
from hearth.engine.extract.markdown_scripts import ScriptDelimiter, mark_scripts
from hearth.engine.extract.markdown_tables import table
from hearth.engine.extract.markdown_tex import mark_tex
from hearth.engine.extract.table_entries import settled_table
from hearth.engine.extract.twin_links import twin_links
from hearth.engine.extract.value_slots import unfilled_value
from hearth.models import ScrapeOptions
from hearth.text.links import link_cleaner

_CONTAINERS = {
    "p",
    "div",
    "section",
    "article",
    "aside",
    "main",
    "body",
    "header",
    "footer",
    "figure",
    "figcaption",
    "tr",
    "dt",
    "dd",
    "dl",
}
_FORMATTED = _CONTAINERS | {
    "a",
    "strong",
    "b",
    "em",
    "i",
    "del",
    "s",
    "code",
    "blockquote",
    "summary",
    "details",
    "button",
    "pre",
    "ul",
    "ol",
    "table",
    "img",
    "input",
    "hr",
}


_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})


def _walk(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _tags(root: ContentNode) -> set[str]:
    """Every tag in the tree, so that a pass over something the page lacks can be left out."""
    found: set[str] = set()
    pending = [root]
    while pending:
        node = pending.pop()
        found.add(node.tag)
        pending.extend(node.children)
    return found


def _inline_code_span(value: str) -> str:
    ticks = "`" * (max((len(m) for m in re.findall(r"`+", value)), default=0) + 1)
    pad = " " if value.startswith("`") or value.endswith("`") else ""
    return ticks + pad + value + pad + ticks


def _inline_code_blocks(node: ContentNode) -> ContentNode:
    """`node` with each code block as inline code: a heading is one line, never a fence.

    Swagger UI puts the API version in a `<pre>` inside the title heading.
    """
    if node.tag == "pre":
        # A block stands apart from the words beside it; spaces keep it so on one line.
        text, _ = extract_code(node)
        code = Inline("code", text=" ".join(text.split()))
        return Inline("span", children=(Inline("#text", " "), code, Inline("#text", " ")))
    children = tuple(_inline_code_blocks(child) for child in node.children)
    if all(new is old for new, old in zip(children, node.children, strict=True)):
        return node
    return type(node)(node.tag, node.text, children, node.attrs)


def fence(text: str, language: str = "") -> str:
    ticks = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", text)), default=0))
    language = re.sub(r"[^a-zA-Z0-9_+.-]", "", language)
    return f"{ticks}{language}\n{text}" + ("" if text.endswith("\n") else "\n") + ticks


# What can open a block at the start of a line, beside a number.
_BLOCK_OPENERS = frozenset("#>-+~=")
_BLOCK_START = re.compile(r"^([ \t]*)(#{1,6}(?=\s|$)|>|[-+](?=\s|$)|~{3,}|-{3,}|={3,})", re.M)
_NUMBER_START = re.compile(r"^([ \t]*\d{1,9})([.)])(?=\s|$)", re.M)
# A heading is no list item, so only "1)" needs the escape there.
_HEADING_NUMBER_START = re.compile(r"^([ \t]*\d{1,9})(\))(?=\s|$)", re.M)
_SPACES = re.compile(r"\s+")
_SPECIAL = re.compile(r"([\\*`_\[\]|<>&])")


def _escape_block_starts(text: str, *, heading: bool = False) -> str:
    # Most text is one line that begins with a letter, where neither pattern can match.
    if "\n" not in text:
        first = text.lstrip(" \t")[:1]
        if first not in _BLOCK_OPENERS and not first.isdigit():
            return text
    # Recheck after joining transparent inline nodes: "1" + ". " is one list opener.
    text = _BLOCK_START.sub(r"\1\\\2", text)
    numbered = _HEADING_NUMBER_START if heading else _NUMBER_START
    return numbered.sub(r"\1\\\2", text)


def _escape(text: str, *, heading: bool = False) -> str:
    text = _SPECIAL.sub(r"\\\1", _SPACES.sub(" ", text))
    return _escape_block_starts(text, heading=heading)


def _markers(node: ContentNode, items: list[ContentNode]) -> list[tuple[str, int]]:
    """Each item's marker, and how far its later lines indent.

    An ordered list that Markdown would number differently keeps its labels as text in a
    bullet list, whose items indent by the bullet alone.
    """
    if node.tag != "ol" or not items:
        return [("- ", 2)] * len(items)
    numbers = ordinals(node, items)
    kind = node.attrs.get("type", "")
    if is_markdown_numbering(numbers, kind):
        return [(f"{number}. ", len(f"{number}. ")) for number in numbers]
    # A backslash keeps "3." from being read as a list marker, as for any text that begins so.
    return [(f"- {label(number, kind)}\\. ", 2) for number in numbers]


# One run of blanks and marks: a repeat inside a repeat would double the work with every quote.
_FENCE = re.compile(r"^[\s>]*(`{3,}|~{3,})")


def _shows_nothing(item: str) -> bool:
    """An item of icons, or of a checkbox whose label is hidden: a filter nobody opened."""
    return not item.replace("[ ]", "").replace("[x]", "").strip(" -\n")


def _tidy(text: str) -> str:
    result: list[str] = []
    in_fence = ""
    for line in text.strip("\n").splitlines():
        match = _FENCE.match(line)
        if match:
            if not in_fence:
                in_fence = match[1]
            elif match[1].startswith(in_fence):
                in_fence = ""
        if in_fence or line.strip() or (result and result[-1]):
            result.append(line if in_fence else line.rstrip())
    return "\n".join(result).strip("\n")


class _Emitter:
    def __init__(self, tree: ContentTree, options: ScrapeOptions) -> None:
        self.base = tree.base_url
        self.options = options
        self.diagrams = tree.diagrams
        # The same hrefs are asked about when a link is read through and when it is written.
        self.clean = link_cleaner()
        tags = _tags(tree.root)
        self.definitions = definition_headings(tree.root) if "dl" in tags else {}
        # The sets below name pictures: without one, each is empty.
        pictures = tree.root if "img" in tags else Block("body")
        self.linked, self.linked_figures = image_links(pictures)
        # Image lines whose words the text already holds (image_alts.py). A linked image
        # keeps its line: the link is the way to the picture (math-wiki-fourier's File:
        # pages, long-wiki-ww2's flag links).
        self.repeated = repeated_descriptions(pictures) - self.linked
        self.named = (
            named_pictures(pictures)
            | numbered_photos(pictures)
            | twin_links(pictures, self.base, self.clean)
        )
        self.long = long_descriptions(pictures)

    def children(self, node: ContentNode, *, heading: bool = False) -> str:
        parts: list[str] = []
        literal: list[str] = []
        pending = list(reversed(node.children))
        while pending:
            child = pending.pop()
            if self._transparent(child):
                # Adjacent labels name separate controls even when the served HTML has
                # no intervening whitespace (the tab selectors in the uv install guide).
                if (
                    child.tag == "label"
                    and child.attrs.get("for")
                    and pending
                    and pending[-1].tag == "label"
                    and pending[-1].attrs.get("for")
                ):
                    pending.append(Inline("#text", " "))
                pending.extend(reversed(child.children))
                continue
            rendered = self.render(child, heading=heading)
            if child.tag in {"#text", "br"} or not rendered.strip():
                literal.append(rendered)
            else:
                parts.extend((_escape_block_starts("".join(literal), heading=heading), rendered))
                literal.clear()
        return "".join((*parts, _escape_block_starts("".join(literal), heading=heading)))

    def _transparent(self, node: ContentNode) -> bool:
        if node.tag in {"#text", "br"} or node.tag in _HEADING_TAGS:
            return False
        if node.tag == "a":
            return not self.options.include_links or not self.clean(
                node.attrs.get("href", ""), self.base
            )
        if is_math_node(node) and tex(node) is not None:
            return False
        return node.tag not in _FORMATTED

    def _link(self, node: ContentNode, text: str, *, heading: bool) -> str:
        url = self.clean(node.attrs.get("href", ""), self.base)
        if not self.options.include_links or not url or not text.strip():
            return text
        link = f"[{text.strip()}]({url.replace('(', '%28').replace(')', '%29')})"
        if heading:
            return text[: len(text) - len(text.lstrip())] + link + text[len(text.rstrip()) :]
        return link

    def _list(self, node: ContentNode) -> str:
        listing = replace(node, children=list_entries(node))
        # Structural section collections (e.g. Javadoc details/member lists) hold full
        # <section>/<article> entries; indenting them as nested bullets breaks headings and fences.
        sections = is_section_list(listing)
        markers = iter(_markers(listing, [c for c in listing.children if c.tag == "li"]))
        text = ""
        apart = False
        for entry in listing.children:
            content = _tidy(self.children(entry)).strip()
            block = sections or entry.tag != "li"
            if not block:
                prefix, indent = next(markers)
                if listing.tag == "ul" and _shows_nothing(content):
                    continue
                first, *later = content.splitlines() or [""]
                lines = (prefix + first, *(" " * indent + line if line else "" for line in later))
                content = "\n".join(lines)
            elif not content:
                continue
            text += ("\n\n" if block or apart else "\n") + content
            apart = block
        return text.lstrip("\n")

    def _table(self, node: ContentNode) -> str:
        settled = settled_table(node)
        body = table(settled.table, self.render)
        caption = next((c for c in settled.table.children if c.tag == "caption"), None)
        if caption and (title := self.render(caption).strip()):
            # Keep a caption's section heading (CDC). Mark plain captions for row queries.
            if not any(child.tag in _HEADING_TAGS for child in _walk(caption)):
                title = "Table: " + " ".join(title.split())
            body = f"{title}\n\n{body}"
        before, after = (
            self.children(Block("div", children=run)).strip()
            for run in (settled.before, settled.after)
        )
        return "\n\n" + "\n\n".join(part for part in (before, body, after) if part) + "\n\n"

    def _code(self, node: ContentNode) -> str:
        text, language = extract_code(node)
        return fence(text, language)

    def _image(self, node: ContentNode) -> str:
        url = self.clean(node.attrs.get("src", ""), self.base)
        labels = self.diagrams.get(url, "") if url else ""
        image = self._picture(node, url)
        if not labels:
            return image
        # An SVG diagram's own labels say what it shows, even without alt text.
        return f"{image or '[Diagram]'}\n\nDiagram text: {_escape(labels)}\n\n"

    def _picture(self, node: ContentNode, url: str | None) -> str:
        alt = node.attrs.get("alt", "")
        try:
            width = float(node.attrs.get("rendered-width", "0"))
            height = float(node.attrs.get("rendered-height", "0"))
        except ValueError:
            return ""
        if width <= 1 or height <= 1:
            return ""
        figure = (
            width >= FIGURE_MIN[0]
            and height >= FIGURE_MIN[1]
            and (id(node) not in self.linked or id(node) in self.linked_figures)
        )
        # A figure's hover text can be its caption, even when its alt is repeated in the page.
        title = " ".join(node.attrs.get("title", "").split()) if figure else ""
        if title == " ".join(alt.split()):
            title = ""
        if self.options.include_images:
            image = f"![{_escape(alt)}]({url})" if url else ""
        elif (
            alt
            and (figure or len(alt.split()) >= 3)
            and id(node) not in self.repeated
            and id(node) not in self.named
            and not (id(node) in self.long and not figure)
        ):
            image = f"[Image: {_escape(alt)}]"
        else:
            image = ""
        return f"{image or '[Image]'} — {_escape(title)}" if title else image

    def _special(self, node: ContentNode) -> str | None:  # noqa: PLR0911 - semantic tag dispatch
        tag = node.tag
        if tag == "pre":
            return "\n\n" + self._code(node) + "\n\n"
        if tag in {"ul", "ol"}:
            return "\n" + self._list(node) + "\n"
        if tag == "table":
            if (
                is_equation_table(node)
                and (blocks := equation_blocks(node, self.render)) is not None
            ):
                return blocks
            return self._table(node)
        if tag == "img":
            return self._image(node)
        if tag == "input":
            return "[x] " if "checked" in node.attrs else "[ ] "
        if tag == "br":
            return "\n"
        if tag == "hr":
            return "\n\n---\n\n"
        source = tex(node) if is_math_node(node) else None
        if source is not None:
            block = node.attrs.get("display") in {"block", "true"}
            return f"\n\n$$\n{source}\n$$\n\n" if block else inline_math(source)
        return None

    def _heading_text(self, node: ContentNode, *, definition: bool = False) -> str:
        # A definition can link a type in its signature. An inline code span would
        # erase that target, whereas a standalone signature is clearest as code.
        literal = (
            not any(c.tag == "a" and plain(c).strip(" ¶#") for c in _walk(node))
            if definition
            else is_code_heading(node)
        )
        if literal and (signature := code_heading_text(node)):
            return _inline_code_span(signature)
        return " ".join(self.children(_inline_code_blocks(node), heading=True).split())

    def render(self, node: ContentNode, *, heading: bool = False) -> str:  # noqa: PLR0911 - semantic tag dispatch
        if node.tag == "#text":
            return (
                node.text
                if isinstance(node, ScriptDelimiter)
                else _escape(node.text, heading=heading)
            )
        special = self._special(node)
        if special is not None:
            return special
        tag = node.tag
        if definition := self.definitions.get(id(node)):
            level, terms = definition
            text = " · ".join(self._heading_text(term, definition=True) for term in terms)
            return ("\n\n" + "#" * level + " " + text + "\n\n") if text else ""
        if tag in _HEADING_TAGS:
            text = self._heading_text(node)
            return ("\n\n" + "#" * int(tag[1]) + " " + text + "\n\n") if text else ""
        text = self.children(node, heading=heading)
        if tag == "button":
            # A disclosure button's label is one line, a block of its own when it holds blocks.
            line = " ".join(text.split())
            held = any(isinstance(child, Block) for child in _walk(node) if child is not node)
            return f"\n\n{line}\n\n" if held and line else line
        if tag == "a":
            return self._link(node, text, heading=heading)
        if tag in {"strong", "b", "dt", "em", "i", "del", "s"}:
            marker = "**" if tag in {"strong", "b", "dt"} else "~~" if tag in {"del", "s"} else "*"
            leading = text[: len(text) - len(text.lstrip())]
            trailing = text[len(text.rstrip()) :]
            text = leading + marker + text.strip() + marker + trailing if text.strip() else text
        if tag == "code":
            # Some syntax highlighters put <pre> inside <code> (article-stripe-idempotency).
            if any(c.tag == "pre" for c in _walk(node)):
                return text
            return _inline_code_span(code_inline_text(node))
        if tag == "blockquote":
            return "\n\n" + "\n".join("> " + line for line in _tidy(text).splitlines()) + "\n\n"
        if tag == "summary":
            if any(c.tag in _HEADING_TAGS for c in _walk(node)):
                return "<summary>\n\n" + text.strip() + "\n\n</summary>\n\n"
            return "<summary>" + text.strip() + "</summary>\n\n"
        if tag == "details":
            return "\n\n<details>\n" + _tidy(text) + "\n</details>\n\n"
        return "\n\n" + text.strip() + "\n\n" if tag in _CONTAINERS and text.strip() else text


_PLACEHOLDER = re.compile(r"\$\{[^{}\n]{1,80}\}|\{\{[^{}\n]{1,80}\}\}")
# A script's template literal that never ran: `${cardName} not available for the seller you
# chose` (an Amazon buy box read on 2026-11-26). Shell variables are upper case (`${HOME}`).
_UNRENDERED = re.compile(r"^\W{0,4}\$\{[a-z]+[A-Z][A-Za-z0-9]*(?:\\?[._][A-Za-z0-9]+)*\}")


def _without_templates(text: str) -> str:
    """Drop prose lines that are only unrendered template placeholders; code is untouched."""
    kept: list[str] = []
    in_fence = ""
    for line in text.split("\n"):
        match = _FENCE.match(line)
        if match:
            if not in_fence:
                in_fence = match[1]
            elif match[1].startswith(in_fence):
                in_fence = ""
        template = (
            not in_fence
            and "`" not in line
            and not line.lstrip().startswith("|")  # a table keeps its rows
            and _PLACEHOLDER.search(line)
            and (_UNRENDERED.match(line) or not re.search(r"\w", _PLACEHOLDER.sub("", line)))
        )
        if not template:
            kept.append(line)
    return "\n".join(kept)


def render_marked_inline(node: ContentNode, tree: ContentTree) -> str:
    """A classified inline fragment inside Markdown, including its boundary whitespace."""
    return _Emitter(ContentTree(node, tree.base_url, tree.diagrams), ScrapeOptions()).render(node)


def _emit(tree: ContentTree, options: ScrapeOptions, language: str) -> str:
    # After the scripts: raw TeX stays TeX and is not turned into x² like a rendered atom.
    root = mark_tex(mark_scripts(tree.root, language=language))
    if options.mode != "full":
        root = mark_dumps(root)
    return _Emitter(ContentTree(root, tree.base_url, tree.diagrams), options).render(root)


def page_markdown(
    tree: ContentTree, options: ScrapeOptions, *, language: str = ""
) -> tuple[str, bool]:
    """Check displayed fields before standalone template lines are removed from the reply."""
    emitted = _emit(tree, options, language)
    return _tidy(_without_templates(emitted)), unfilled_value(emitted)


def to_markdown(
    tree: ContentTree,
    options: ScrapeOptions | None = None,
    *,
    language: str = "",
) -> str:
    return _tidy(_without_templates(_emit(tree, options or ScrapeOptions(), language)))
