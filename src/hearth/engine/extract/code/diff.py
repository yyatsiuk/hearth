"""Code-block text extraction, diff-line markers, code headings and section lists.

Diff conventions covered (verified from upstream docs read through hearth):
- Shiki `@shikijs/transformers` (`transformerNotationDiff`, VitePress/Astro/Nextra):
  `line diff add` / `line diff remove`, `has-diff` on `<pre>`.
- Expressive Code (`@expressive-code/plugin-text-markers`, Astro Starlight):
  `ec-line highlight ins` / `ec-line highlight del` and inline `<ins>` / `<del>`.
- rehype-prism-plus (Next.js/MDX/Gatsby): `code-line inserted` / `code-line deleted`.
- Prism (`prism-diff-highlight`): `inserted` / `deleted` / `inserted-sign` / `deleted-sign`.
- highlight.js: `hljs-addition` / `hljs-deletion`.
- Pygments (Sphinx/MkDocs/Chroma/Rouge): `gi` (`Generic.Inserted`) / `gd` (`Generic.Deleted`).
- Docusaurus magic comments & generic diff classes: `code-block-diff-add-line`,
  `code-block-diff-remove-line`, `diff-add`, `diff-remove`, `line-add`, `line-remove`,
  `blob-code-addition`, `blob-code-deletion`, `d2h-ins`, `d2h-del`.
- Standard HTML `<ins>` and `<del>` elements wrapping lines inside code blocks.
"""

from __future__ import annotations

from collections.abc import Iterator

from hearth.engine.content import ContentNode, plain
from hearth.engine.extract.code.blocks import CODE_LINE_CLASSES, is_code_chrome
from hearth.engine.extract.code.fields import language_from_attrs

_DIFF_REMOVE_EXACT = frozenset(
    {
        "diff-remove",
        "diff-removed",
        "diff-del",
        "diff-delete",
        "diff-deletion",
        "diff-remove-line",
        "code-block-diff-remove-line",
        "line-remove",
        "line-del",
        "line-deleted",
        "hljs-deletion",
        "deleted",
        "deleted-sign",
        "blob-code-deletion",
        "d2h-del",
        "gd",
    }
)
_DIFF_ADD_EXACT = frozenset(
    {
        "diff-add",
        "diff-added",
        "diff-ins",
        "diff-insert",
        "diff-insertion",
        "diff-add-line",
        "code-block-diff-add-line",
        "line-add",
        "line-ins",
        "line-inserted",
        "hljs-addition",
        "inserted",
        "inserted-sign",
        "blob-code-addition",
        "d2h-ins",
        "gi",
    }
)
_DIFF_SHORT_REMOVE = frozenset({"remove", "del"})
_DIFF_SHORT_ADD = frozenset({"add", "ins"})
_DIFF_CONTEXT_CLASSES = CODE_LINE_CLASSES | frozenset({"diff", "has-diff", "highlight"})

_CODE_HEADING_CLASSES = frozenset(
    {
        "code-header",
        "code-heading",
        "code-title",
        "signature",
        "sig",
        "sig-object",
        "method-signature",
        "func-signature",
        "fn-signature",
        "item-decl",
    }
)


def is_section_list(node: ContentNode) -> bool:
    """A <ul> whose non-empty items are all <section>/<article> elements (e.g. Javadoc)."""
    if node.tag != "ul":
        return False
    items = [c for c in node.children if c.tag == "li" and plain(c).strip()]
    if not items:
        return False
    for li in items:
        elems = [
            c
            for c in li.children
            if not (c.tag == "#text" and not c.text.strip()) and not c.tag.startswith("::")
        ]
        if not elems or not all(e.tag in {"section", "article"} for e in elems):
            return False
    return True


def is_code_heading(node: ContentNode) -> bool:
    """Whether an h1-h6 heading is marked by the page as a code/signature header."""
    tokens = {t.lower() for t in node.attrs.get("class", "").split() if t}
    return bool(tokens & _CODE_HEADING_CLASSES)


def _walk_content(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk_content(child)


def content_language(node: ContentNode) -> str:
    """Language declared on a <pre> or any descendant element."""
    for item in _walk_content(node):
        if lang := language_from_attrs(item.attrs):
            return lang
    return ""


def _diff_mark(node: ContentNode, *, diff_context: bool) -> str:
    if node.tag in {"ins", "del"}:
        return "add" if node.tag == "ins" else "remove"
    tokens = {t.lower() for t in node.attrs.get("class", "").split() if t}
    if tokens & _DIFF_REMOVE_EXACT:
        return "remove"
    if tokens & _DIFF_ADD_EXACT:
        return "add"
    if diff_context or bool(tokens & _DIFF_CONTEXT_CLASSES):
        if tokens & _DIFF_SHORT_REMOVE:
            return "remove"
        if tokens & _DIFF_SHORT_ADD:
            return "add"
    return ""


def _has_diff_ancestor_hint(node: ContentNode) -> bool:
    tokens = {t.lower() for t in node.attrs.get("class", "").split() if t}
    return bool(tokens & {"has-diff", "diff"})


def _collect_segments(
    node: ContentNode,
    *,
    is_root: bool,
    inherited_mark: str,
    diff_context: bool,
    out: list[tuple[str, str]],
) -> None:
    if not is_root and is_code_chrome(node):
        return
    mark = inherited_mark or ("" if is_root else _diff_mark(node, diff_context=diff_context))
    ctx = diff_context or _has_diff_ancestor_hint(node)
    if node.tag == "#text":
        # CodeMirror puts a lone zero-width space on empty lines; treat it as empty.
        if node.text and node.text != "\u200b":
            out.append((node.text, mark))
        return
    # Slate renders each source line as a block div without newline text (spa-wandb-layernorm).
    if (
        is_root
        and node.children
        and not node.text
        and all(
            c.tag == "div" and c.attrs.get("data-slate-node") == "element" for c in node.children
        )
    ):
        for idx, child in enumerate(node.children):
            if idx > 0 and (not out or not out[-1][0].endswith("\n")):
                out.append(("\n", ""))
            _collect_segments(child, is_root=False, inherited_mark=mark, diff_context=ctx, out=out)
        return
    if node.text:
        out.append((node.text, mark))
    children = node.children
    # Strip direct whitespace padding around a sole <code> inside <pre> (Javadoc `<pre> <code>`).
    if is_root and not node.text and sum(1 for c in children if c.tag == "code") == 1:
        non_ws = [c for c in children if not (c.tag == "#text" and not c.text.strip())]
        if len(non_ws) == 1 and non_ws[0].tag == "code" and len(children) > 1:
            children = (non_ws[0],)
    before = len(out)
    for child in children:
        _collect_segments(child, is_root=False, inherited_mark=mark, diff_context=ctx, out=out)
    # Record an empty line that itself carries a diff mark (e.g. a blank added/removed line).
    if mark and len(out) == before:
        out.append(("", mark))


def _split_diff_lines(
    segments: list[tuple[str, str]],
) -> tuple[list[tuple[str, str]], bool]:
    lines: list[tuple[list[str], set[str], set[str]]] = [([], set(), set())]
    for text, mark in segments:
        for idx, part in enumerate(text.split("\n")):
            if idx > 0:
                lines.append(([], set(), set()))
            if part:
                lines[-1][0].append(part)
                if part.strip():
                    lines[-1][1].add(mark)
                elif mark:
                    lines[-1][2].add(mark)
            elif mark:
                lines[-1][2].add(mark)
    trailing_newline = bool(segments) and segments[-1][0].endswith("\n")
    if trailing_newline and lines and not lines[-1][0] and not lines[-1][2]:
        lines.pop()
    records = [
        ("".join(parts), next(iter(m)) if len(m) == 1 else "")
        for parts, content_marks, blank_marks in lines
        for m in (content_marks or blank_marks,)
    ]
    return records, trailing_newline


def _apply_diff_markers(segments: list[tuple[str, str]]) -> tuple[str, bool]:
    """Assemble text from (fragment, mark) runs, adding +/- prefixes when diff marks exist."""
    raw = "".join(text for text, _ in segments)
    if not any(mark for _, mark in segments):
        return raw, False
    records, trailing_newline = _split_diff_lines(segments)
    marked = [(text, mark) for text, mark in records if mark]
    if not marked:
        return raw, False
    # Prism/Pygments/hljs diff lexers already carry literal +/- signs on marked lines.
    if all(
        (mark == "add" and text.startswith("+")) or (mark == "remove" and text.startswith("-"))
        for text, mark in marked
    ):
        return raw, True
    prefixes = {"remove": "- ", "add": "+ "}
    formatted = [
        prefixes[mark] + text if mark in prefixes else ("  " + text if text else "")
        for text, mark in records
    ]
    result = "\n".join(formatted)
    return (result + "\n" if trailing_newline else result), True


def extract_code(node: ContentNode) -> tuple[str, str]:
    """Return (code_text, fence_language) for a <pre> block, honoring diff marks and chrome."""
    segments: list[tuple[str, str]] = []
    _collect_segments(
        node,
        is_root=True,
        inherited_mark="",
        diff_context=_has_diff_ancestor_hint(node),
        out=segments,
    )
    text, is_diff = _apply_diff_markers(segments)
    # Mirror HTML5's leading-newline trim when `<pre> <code>\n...\n </code></pre>` pads <code>.
    if (
        node.children
        and any(c.tag == "code" for c in node.children)
        and node.children[0].tag == "#text"
        and not node.children[0].text.strip()
        and text.startswith("\n")
    ):
        text = text[1:]
        if text.endswith(("\n ", "\n\t")):
            text = text[:-1]
    return text, ("diff" if is_diff else content_language(node))


def code_inline_text(node: ContentNode) -> str:
    """Plain text of an inline <code> element, dropping gutters and UI chrome."""
    if is_code_chrome(node):
        return ""
    if node.tag == "#text":
        return "" if node.text == "\u200b" else node.text
    return node.text + "".join(code_inline_text(c) for c in node.children)


def code_heading_text(node: ContentNode) -> str:
    """Single-line code text of a code-marked heading, spacing block children cleanly."""
    parts: list[str] = []

    def gather(item: ContentNode) -> None:
        if item is not node and is_code_chrome(item):
            return
        if item.tag == "#text":
            parts.append(item.text)
            return
        block = item is not node and item.tag in {"div", "p", "br"}
        if block:
            parts.append(" ")
        if item.text:
            parts.append(item.text)
        for child in item.children:
            gather(child)
        if block:
            parts.append(" ")

    gather(node)
    return " ".join("".join(parts).split())
