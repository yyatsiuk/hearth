"""General markup rules for code containers, line-number gutters and code-block UI chrome.

Every rule is stated in terms of HTML structure, roles, attributes and common highlighter
conventions, never host names. Both rendered Chrome snapshots and layout-free plain-HTTP
snapshots pass through these pure functions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.engine.content import ContentNode, plain
from hearth.engine.extract.article_body import site_names
from hearth.engine.extract.code.fields import language_from_attrs
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

# Token classes inside SyntaxHighlighter <code> elements that are not language names.
_SH_TOKENS = frozenset(
    {
        "plain",
        "keyword",
        "spaces",
        "string",
        "comments",
        "comment",
        "value",
        "constants",
        "preprocessor",
        "variable",
        "functions",
        "color1",
        "color2",
        "color3",
        "script",
        "bold",
    }
)
# Gutter classes across Prism, Pygments, Rouge, highlight.js, GitHub, CodeMirror, Ace, Monaco.
_GUTTER_CLASSES = frozenset(
    {
        "line-number",
        "line-numbers",
        "line-numbers-rows",
        "linenos",
        "lineno",
        "gutter",
        "gutters",
        "hljs-ln-numbers",
        "rouge-gutter",
        "blob-num",
        "diff-line-num",
        "codemirror-gutters",
        "codemirror-gutter",
        "codemirror-linenumber",
        "cm-gutters",
        "cm-gutter",
        "cm-linenumbers",
        "cm-foldgutter",
        "ace_gutter",
        "margin-view-overlays",
    }
)
# Line-element classes that carry code even when also carrying `line-number`
# (rehype-prism-plus draws line numbers via ::before on `<div class="code-line line-number">`).
CODE_LINE_CLASSES = frozenset(
    {
        "line",
        "code-line",
        "ec-line",
        "cm-line",
        "codemirror-line",
        "view-line",
        "hljs-ln-code",
        "blob-code",
    }
)
# Explicit UI chrome roles inside code blocks (not `button`: Stripe puts role="button" on
# clickable inline API keys and charge IDs inside code examples).
_CHROME_ROLES = frozenset(
    {"toolbar", "menubar", "tablist", "tab", "status", "alert", "progressbar"}
)
_CHROME_CLASS = re.compile(
    r"(?:^|[-_])(?:"
    r"btn|button|buttons|toolbar|copy|copied|fullscreen|playground|"
    r"compiler[-_]info|explainer|opt[-_]box|code[-_]language|code[-_]actions|"
    r"run[-_]button|expand[-_]button|toggle[-_]button|show[-_]more|open[-_]editor"
    r")(?:[-_]|$)",
    re.IGNORECASE,
)
# Names of a page's text as well as of a control.
_COPY = re.compile(r"(?:^|[-_])(?:copy|explainer)$", re.IGNORECASE)
# The longest label of such a control measured beside a code block had 27 characters.
_CONTROL_LABEL = 40
_ACTION_LABEL = re.compile(
    r"^(?:copy|copied|run|play|open in playground|expand|collapse|show \d+|show more|show less)",
    re.IGNORECASE,
)
_EDITOR_MEASURES = frozenset(
    {"codemirror-measure", "codemirror-cursors", "codemirror-cursor", "cm-cursorlayer"}
)
# Decorative language badge sitting beside <pre> inside a wrapper (VitePress `<span class="lang">`).
_LANG_BADGE_CLASSES = frozenset({"lang", "code-lang", "code-language", "language-label"})
_INLINE_PARENTS = frozenset({"a", "p", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th"})


def number_gutter(tag: str, items: Sequence[str]) -> bool:
    """A list whose items are the line numbers 1, 2, 3...: a gutter whatever its class.

    CSDN draws its line numbers as `<ul class="pre-numbering">` beside the code.
    """
    numbers = [str(number) for number in range(1, len(items) + 1)]
    return tag in {"ul", "ol"} and bool(items) and [item.strip() for item in items] == numbers


def _class_tokens(node: Node | ContentNode) -> set[str]:
    return {token.lower() for token in node.attrs.get("class", "").split() if token}


def is_gutter_attrs(classes_str: str) -> bool:
    """Whether an element's class names mark it as a line-number gutter, not a code line."""
    tokens = {token.lower() for token in classes_str.split() if token}
    if tokens & CODE_LINE_CLASSES:
        return False
    lowered = classes_str.lower()
    return bool(tokens & _GUTTER_CLASSES) or "linenumbers" in lowered or "line-numbers" in lowered


def is_code_gutter(node: Node | ContentNode) -> bool:
    if is_gutter_attrs(node.attrs.get("class", "")):
        return True
    if node.tag in {"ul", "ol"}:
        if isinstance(node, Node):
            items = [c for c in node.children if text_content(c).strip()]
            return all(item.tag == "li" for item in items) and number_gutter(
                node.tag, [text_content(item) for item in items]
            )
        items_c = [c for c in node.children if plain(c).strip()]
        return all(item.tag == "li" for item in items_c) and number_gutter(
            node.tag, [plain(item) for item in items_c]
        )
    return False


def _node_text(node: Node | ContentNode) -> str:
    return text_content(node) if isinstance(node, Node) else plain(node)


def _code_control(node: Node | ContentNode) -> bool | None:
    """Whether the tag, the role or an attribute makes it a control, or code; None: neither."""
    # Without attributes only a control's tag, or a list that numbers lines, can make chrome.
    if node.tag == "#text" or (
        not node.attrs and node.tag not in {"button", "summary", "textarea", "ul", "ol"}
    ):
        return False
    if (
        node.tag in {"button", "summary", "textarea"}
        or "data-nosnippet" in node.attrs
        or node.attrs.get("role", "").lower() in _CHROME_ROLES
        or ("data-slate-zero-width" in node.attrs and node.attrs.get("data-slate-length") == "0")
        or is_code_gutter(node)
    ):
        return True
    tokens = _class_tokens(node)
    if tokens & _EDITOR_MEASURES:
        return True
    if node.attrs.get("role", "").lower() == "button":
        label = node.attrs.get("aria-label", "").strip() or _node_text(node).strip()
        if label and _ACTION_LABEL.match(label):
            return True
    # Syntax token spans and actual <code> / line elements are code, never chrome.
    if node.tag == "code" or "token" in tokens or (tokens & CODE_LINE_CLASSES):
        return False
    return None


def is_code_chrome(node: Node | ContentNode) -> bool:
    """Interface controls, toggles, overlays and gutters sitting inside a code block."""
    control = _code_control(node)
    if control is not None:
        return control
    return any(_CHROME_CLASS.search(token) for token in _class_tokens(node))


def _chrome_beside(node: Node) -> bool:
    """A control beside a code block. "copy" is also the text of a page ("body-copy"), so that
    word alone names a control only where it says little, and `copy()` can be a method."""
    control = _code_control(node)
    if control is not None:
        return control
    named = [t for t in node.attrs.get("class", "").split() if _CHROME_CLASS.search(t)]
    if not named or not any(map(_CHROME_CLASS.search, site_names(node, " ".join(named)).split())):
        return False
    return not all(map(_COPY.search, named)) or len(text_content(node).strip()) <= _CONTROL_LABEL


def _syntaxhighlighter_token_lang(node: Node) -> str:
    """Infer language from uniform `<code class="<lang> keyword">` tokens (SyntaxHighlighter)."""
    langs: set[str] = set()
    for child in walk(node):
        if child.tag != "code":
            continue
        tokens = child.attrs.get("class", "").split()
        if len(tokens) >= 2 and tokens[1].lower() in _SH_TOKENS:
            langs.add(tokens[0].lower())
    return next(iter(langs)) if len(langs) == 1 else ""


def _non_empty_elements(children: tuple[Node, ...]) -> list[Node]:
    return [
        c
        for c in children
        if not (c.tag == "#text" and not c.text.strip())
        and c.tag != "#comment"
        and not c.tag.startswith("::")
    ]


def _is_code_only_line(node: Node) -> bool:
    """A block line whose non-empty content consists solely of <code> elements and whitespace."""
    if node.tag not in {"div", "p", "li", "span"}:
        return False
    has_code = False
    for child in node.children:
        if child.tag == "#text":
            if child.text.strip():
                return False
        elif child.tag == "code":
            has_code = True
        elif child.tag in {"br", "#comment"} or child.tag.startswith("::"):
            continue
        else:
            return False
    return has_code


def _is_code_line_element(node: Node, *, highlighter_context: bool) -> bool:
    if node.tag in {"#text", "#comment"} or node.tag.startswith("::"):
        return False
    tokens = _class_tokens(node)
    if (tokens & (CODE_LINE_CLASSES - {"line"})) or (highlighter_context and "line" in tokens):
        return True
    return _is_code_only_line(node)


def _is_highlighter_container(node: Node) -> bool:
    if not node.attrs:  # named by a class or a language attribute
        return False
    tokens = _class_tokens(node)
    return bool(
        tokens
        & {
            "syntaxhighlighter",
            "highlight",
            "highlighttable",
            "rouge-table",
            "codehilite",
            "sourcecode",
            "shiki",
            "expressive-code",
            "code-block",
            "codeblock",
        }
        or language_from_attrs(node.attrs)
    )


def _normalize_nbsp_spaces(node: Node) -> Node:
    """Replace NBSP indentation inside non-<pre> syntax highlighter blocks with plain spaces."""
    if node.tag == "#text":
        return replace(node, text=node.text.replace("\xa0", " ")) if "\xa0" in node.text else node
    return with_children(node, tuple(_normalize_nbsp_spaces(c) for c in node.children))


def _rows_of_table(table: Node) -> list[Node]:
    rows: list[Node] = []
    for child in table.children:
        if child.tag == "tr":
            rows.append(child)
        elif child.tag in {"thead", "tbody", "tfoot"}:
            rows.extend(c for c in child.children if c.tag == "tr")
    return rows


def _is_gutter_cell(cell: Node, index: int | None = None) -> bool:
    if is_gutter_attrs(cell.attrs.get("class", "")):
        return True
    text = text_content(cell).strip()
    if index is not None and text == str(index):
        return True
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return len(lines) >= 2 and lines == [str(i) for i in range(1, len(lines) + 1)]


def _is_code_cell(cell: Node, *, highlighter_context: bool) -> bool:
    if _class_tokens(cell) & {"code", "rouge-code", "hljs-ln-code", "blob-code", "code-line"}:
        return True
    elems = _non_empty_elements(cell.children)
    if len(elems) == 1 and elems[0].tag == "pre":
        return True
    return bool(elems) and all(
        _is_code_line_element(e, highlighter_context=highlighter_context)
        or (
            e.tag == "div"
            and bool(_non_empty_elements(e.children))
            and all(
                _is_code_line_element(gc, highlighter_context=True)
                for gc in _non_empty_elements(e.children)
            )
        )
        for e in elems
    )


def _build_promoted_pre(node: Node, *, lang: str, attrs: dict[str, str]) -> Node:
    if lang and not language_from_attrs(attrs):
        attrs["data-code-lang"] = lang
    return Node("pre", attrs=attrs, rect=node.rect, styles=node.styles, children=node.children)


def _promote_single_row_table(row: Node, *, ctx: bool, lang: str) -> Node | None:
    cells = [c for c in row.children if c.tag == "td"]
    if len(cells) == 1 and _is_code_cell(cells[0], highlighter_context=ctx):
        code_cell = cells[0]
    elif (
        len(cells) == 2
        and _is_gutter_cell(cells[0])
        and _is_code_cell(cells[1], highlighter_context=ctx)
    ):
        code_cell = cells[1]
    else:
        return None
    inner = _non_empty_elements(code_cell.children)
    if len(inner) == 1 and inner[0].tag == "pre":
        attrs = dict(inner[0].attrs)
        if lang and not language_from_attrs(attrs):
            attrs["data-code-lang"] = lang
        return replace(inner[0], attrs=attrs)
    return _build_promoted_pre(
        _normalize_nbsp_spaces(code_cell), lang=lang, attrs=dict(code_cell.attrs)
    )


def _promote_multi_row_table(table: Node, rows: list[Node], *, ctx: bool, lang: str) -> Node | None:
    code_cells: list[Node] = []
    for row_idx, row in enumerate(rows, 1):
        cells = [c for c in row.children if c.tag == "td"]
        if len(cells) == 2 and _is_gutter_cell(cells[0], row_idx):
            cell = cells[1]
        elif len(cells) == 1 and ctx:
            cell = cells[0]
        else:
            return None
        if not _is_code_cell(cell, highlighter_context=ctx):
            return None
        code_cells.append(
            replace(
                _normalize_nbsp_spaces(cell),
                tag="div",
                styles={**cell.styles, "display": "block"},
            )
        )
    attrs = dict(table.attrs)
    if lang:
        attrs["data-code-lang"] = lang
    return Node(
        "pre", attrs=attrs, rect=table.rect, styles=table.styles, children=tuple(code_cells)
    )


def _promote_code_table(table: Node, *, highlighter_context: bool) -> Node | None:
    """Turn a syntax-highlighter code table (gutter + code cells) into a single <pre>."""
    if any(n.tag in {"th", "caption"} for n in walk(table)):
        return None
    rows = _rows_of_table(table)
    if not rows:
        return None
    ctx = highlighter_context or _is_highlighter_container(table)
    lang = language_from_attrs(table.attrs) or _syntaxhighlighter_token_lang(table)
    if len(rows) == 1:
        return _promote_single_row_table(rows[0], ctx=ctx, lang=lang)
    return _promote_multi_row_table(table, rows, ctx=ctx, lang=lang)


def _is_block_code_element(node: Node, *, in_inline_parent: bool) -> bool:
    """Whether a <code> outside <pre> represents a multi-line or block code example."""
    if node.tag != "code" or in_inline_parent or any(c.tag == "pre" for c in walk(node)):
        return False
    elems = _non_empty_elements(node.children)
    has_lines = any(
        c.tag in {"div", "p", "li"}
        or (
            c.tag == "span"
            and (c.styles.get("display") == "block" or bool(_class_tokens(c) & CODE_LINE_CLASSES))
        )
        for c in elems
    )
    if has_lines or (any(c.tag == "br" for c in node.children) and len(elems) >= 2):
        return True
    display_block = node.styles.get("display") == "block"
    pre_ws = node.styles.get("white-space") in {"pre", "pre-wrap"}
    text = text_content(node)
    return ((display_block or pre_ws) and "\n" in text.strip("\n")) or (
        display_block and bool(language_from_attrs(node.attrs)) and bool(text.strip())
    )


def _is_code_line_container(node: Node, *, highlighter_context: bool) -> bool:
    """A non-<pre> container whose children are syntax-highlighted code lines or token runs."""
    # The search for headings and tables reads the whole subtree, so it comes last: the
    # direct children already rule out almost every container.
    return (
        node.tag in {"div", "section", "figure", "ol", "ul"}
        and _holds_code_lines(node, highlighter_context=highlighter_context)
        and not any(
            c.tag in {"pre", "h1", "h2", "h3", "h4", "h5", "h6", "table"} for c in walk(node)
        )
    )


def _holds_code_lines(node: Node, *, highlighter_context: bool) -> bool:
    elems = _non_empty_elements(node.children)
    if not elems:
        return False
    ctx = highlighter_context or _is_highlighter_container(node)
    if node.tag in {"ol", "ul"}:
        # Only code-line lists (`<ol class="linenums">`), never bullet lists of API names.
        return (
            (ctx or bool(_class_tokens(node) & {"linenums", "code-lines"}))
            and not is_code_gutter(node)
            and all(c.tag == "li" for c in elems)
        )
    if all(_is_code_line_element(e, highlighter_context=ctx) for e in elems):
        only = elems[0]
        return (
            len(elems) >= 2
            or bool(_class_tokens(only) & (CODE_LINE_CLASSES - {"line"}))
            or (ctx and sum(1 for c in only.children if c.tag == "code") >= 2)
        )
    return ctx and len(elems) >= 2 and all(e.tag == "code" for e in elems)


def _is_decorative_lang_badge(node: Node, lang: str) -> bool:
    if node.tag not in {"span", "div"} or not (_class_tokens(node) & _LANG_BADGE_CLASSES):
        return False
    label = text_content(node).strip()
    if not label or len(label) > 24 or len(label.split()) > 1:
        return False
    return not lang or label.lower() == lang.lower() or len(label) <= 12


def _unwrap_code_wrapper(node: Node, children: tuple[Node, ...]) -> Node:
    """Propagate language from a code wrapper and drop sibling badges/gutters/toolbars."""
    pres = [c for c in children if c.tag == "pre"]
    if len(pres) != 1:
        return with_children(node, children)
    pre = pres[0]
    wrapper_lang = language_from_attrs(node.attrs)
    if wrapper_lang and not language_from_attrs(pre.attrs):
        pre = replace(pre, attrs={**pre.attrs, "data-code-lang": wrapper_lang})
    effective_lang = language_from_attrs(pre.attrs) or wrapper_lang
    kept: list[Node] = []
    for child in children:
        if child is pres[0]:
            kept.append(pre)
        elif not (
            is_code_gutter(child)
            or _chrome_beside(child)
            or (wrapper_lang and _is_decorative_lang_badge(child, effective_lang))
        ):
            kept.append(child)
    return with_children(node, tuple(kept))


def normalize_code_blocks(
    node: Node, *, in_pre: bool = False, in_inline: bool = False, highlighter: bool = False
) -> Node:
    """Normalize non-<pre> code containers into <pre> and clean code-wrapper chrome."""
    if node.tag == "#text" or in_pre or node.tag == "pre":
        return node
    ctx = highlighter or _is_highlighter_container(node)
    if node.tag == "table" and (promoted := _promote_code_table(node, highlighter_context=ctx)):
        return promoted
    if _is_block_code_element(node, in_inline_parent=in_inline):
        lang = language_from_attrs(node.attrs)
        return _build_promoted_pre(node, lang=lang, attrs=dict(node.attrs))
    if _is_code_line_container(node, highlighter_context=ctx):
        lang = language_from_attrs(node.attrs) or _syntaxhighlighter_token_lang(node)
        normalized = _normalize_nbsp_spaces(node)
        if normalized.tag in {"ol", "ul"}:
            lined = tuple(
                replace(c, styles={**c.styles, "display": "block"}) if c.tag == "li" else c
                for c in normalized.children
            )
            normalized = replace(normalized, children=lined)
        return _build_promoted_pre(normalized, lang=lang, attrs=dict(node.attrs))
    inline_child = in_inline or node.tag in _INLINE_PARENTS
    children = tuple(
        normalize_code_blocks(child, in_pre=False, in_inline=inline_child, highlighter=ctx)
        for child in node.children
    )
    if node.tag in {"div", "figure", "section"} and any(c.tag == "pre" for c in children):
        return _unwrap_code_wrapper(node, children)
    return with_children(node, children)
