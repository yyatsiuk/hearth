"""Preserve inline script boundaries before prose, code and table cells are emitted."""

import re
from collections.abc import Iterator
from dataclasses import replace

from hearth.engine.content import ContentNode, Inline, plain
from hearth.engine.extract.markdown_math import is_equation_table, is_math_node, tex
from hearth.engine.extract.markdown_typography import typography_marks

SCRIPT_TAGS = frozenset({"sup", "sub", "msup", "msub", "msubsup"})
_DIGITS = "0123456789+-\u2212"
_DIGIT_FORMS = {
    "sup": str.maketrans(_DIGITS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻"),
    "sub": str.maketrans(_DIGITS, "₀₁₂₃₄₅₆₇₈₉₊₋₋"),
}
_NOTE_CLASSES = {"reference", "ltx_note_mark", "footnote-ref", "footnote-reference", "ameta"}
_NOTE_ANCHOR = re.compile(r"#(?:fn|footnote|endnote|cite|bib|ref|aff)(?:[-_.:]|\d)", re.I)
_NOTE_DEFINITION = re.compile(r"^(\d{1,3})[.)]?\s+[^\W\d_]+\s+\w")
_NOTE_SYMBOLS = re.compile(r"[†‡§¶*#®™$,?]+")


_TOKEN_TAGS = frozenset({"span", "mrow", "mstyle", "mn", "mi", "mo", "mtext", "#text"})
_LABEL_WORD = re.compile(r"\b[A-Z][A-Za-z]{2,}\b")
_ATOM = re.compile(
    r"([A-Za-z]+|[0-9]+(?:\.[0-9]+)?)((?:[_^](?:\{[-+\u2212.A-Za-z0-9]+\}|[A-Za-z0-9])){1,2})"
)
_INDEX = re.compile(r"([_^])(?:\{([^{}]+)\}|(.))")


class ScriptDelimiter(Inline):
    """A generated <sup>, </sup>, <sub> or </sub>. Page text is still escaped."""


def _walk(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _wrap(children: tuple[ContentNode, ...], left: str, right: str, *, html: bool) -> Inline:
    marker = ScriptDelimiter if html else Inline
    return Inline("span", children=(marker("#text", left), *children, marker("#text", right)))


def note_context(node: ContentNode) -> bool:
    if node.tag == "a" and node.attrs.get("href"):
        if _NOTE_ANCHOR.search(node.attrs["href"]):
            return True
        # A lone raised label is also a reference when the publisher uses opaque
        # fragment IDs. A link around an entire expression, such as x², is not.
        label = node
        while label.tag in {"a", "span", "b", "strong", "i", "em"}:
            children = [c for c in label.children if c.tag != "#text" or c.text.strip()]
            if len(children) != 1:
                break
            label = children[0]
        if label.tag == "sup" and (
            "#" in node.attrs["href"] or _reference_mark(plain(label).strip())
        ):
            return True
    return (
        node.tag == "dt-fn"
        or node.attrs.get("role") in {"doc-noteref", "doc-biblioref"}
        or not _NOTE_CLASSES.isdisjoint(node.attrs.get("class", "").split())
    )


def _digits(node: ContentNode, tag: str) -> ContentNode:
    if node.tag == "#text":
        return replace(node, text=node.text.translate(_DIGIT_FORMS[tag]))
    return replace(node, children=tuple(_digits(c, tag) for c in node.children))


def _reference_mark(label: str) -> bool:
    return label.isdecimal() or bool(_NOTE_SYMBOLS.fullmatch(label))


def _note_label(node: ContentNode, core: str, note: bool) -> ContentNode | None:
    children = node.children
    if (core.startswith("[") and core.endswith("]")) or core in {"®", "™", "$", ","}:
        return node
    if note or any(
        n.tag == "a"
        and (href := n.attrs.get("href"))
        and ("#" in href or (_reference_mark(core) and plain(n).strip() == core))
        for n in _walk(node)
    ):
        # A dagger or star can mark an adjoint or dual. Drop its raised styling
        # only when the surrounding markup identifies a note.
        if _NOTE_SYMBOLS.fullmatch(core):
            return node
        # Existing linked/bracketed notes keep their label. A bare number needs brackets
        # even when the caller turns links off (LaTeXML footnotes, wiki table notes).
        if core.endswith(",") and len(children) == 1 and children[0].tag == "#text":
            label = Inline("#text", children[0].text.rstrip().removesuffix(","))
            return Inline(
                "span", children=(_wrap((label,), "[", "]", html=False), Inline("#text", ","))
            )
        if re.fullmatch(r"[\w*,†‡-]+(?:,\s*[\w*,†‡-]+)*", core):
            return _wrap(children, "[", "]", html=False)
        return node
    return None


def _script(tag: str, node: ContentNode, *, note: bool | None = None) -> ContentNode:
    children = node.children
    raw = plain(node)
    core = raw.strip()
    if not core:
        return node
    if tag == "sup" and note is not None and (label := _note_label(node, core, note)) is not None:
        return label
    if all(c in _DIGITS for c in core) and not any(n.tag == "a" for n in _walk(node)):
        return _digits(node, tag)
    # Unicode has no complete script alphabet. Keep the whole operand scoped, like PDF.
    # Token boundaries are not literal line starts: <mo>+</mo> within k+1 needs no escape.
    if all(n.tag in _TOKEN_TAGS and not isinstance(n, ScriptDelimiter) for n in _walk(node)):
        children = (Inline("#text", raw),)
    return _wrap(children, f"<{tag}>", f"</{tag}>", html=True)


def _operand(node: ContentNode) -> tuple[ContentNode, bool]:
    """The operand and whether it needs parentheses when used as a base."""
    args = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    if node.tag in {"mstyle", "mrow", "semantics", "mpadded"}:
        args = [c for c in args if c.tag not in {"annotation", "annotation-xml"}]
        if len(args) == 1:
            return _operand(args[0])
        content = tuple(_operand(arg)[0] for arg in args)
        result = Inline("span", children=content)
        if all(n.tag in _TOKEN_TAGS and not isinstance(n, ScriptDelimiter) for n in _walk(result)):
            return Inline("#text", plain(result)), True
        return result, True
    if node.tag == "mfrac" and len(args) == 2:
        numerator, denominator = (_operand(arg)[0] for arg in args)
        return Inline(
            "span",
            children=(
                _wrap((numerator,), "(", ")", html=False),
                Inline("#text", "/"),
                _wrap((denominator,), "(", ")", html=False),
            ),
        ), True
    if node.tag == "msqrt":
        return _wrap(tuple(_operand(arg)[0] for arg in args), "√(", ")", html=False), False
    return node, node.tag in SCRIPT_TAGS


def _mathml(node: ContentNode) -> ContentNode:
    args = tuple(c for c in node.children if c.tag != "#text" or c.text.strip())
    if not args:
        return node
    base, group = _operand(args[0])
    if group:
        base = _wrap((base,), "(", ")", html=False)
    tags = ("sub", "sup") if node.tag == "msubsup" else (node.tag[1:],)
    marks = tuple(
        _script(tags[min(i, len(tags) - 1)], Inline("span", children=(_operand(arg)[0],)))
        for i, arg in enumerate(args[1:])
    )
    return replace(node, children=(base, *marks))


def _atom(source: str) -> ContentNode | None:
    """A complete, simple TeX atom can use the prose convention; other TeX stays intact."""
    match = _ATOM.fullmatch(source.strip())
    if not match:
        return None
    parts: list[ContentNode] = [Inline("#text", match[1])]
    for index in _INDEX.finditer(match[2]):
        text = Inline("#text", index[2] or index[3])
        parts.append(_script("sup" if index[1] == "^" else "sub", Inline("span", children=(text,))))
    return Inline("span", children=tuple(parts))


def _note_call(previous: ContentNode, definition: str, *, cell: str) -> bool:
    label = plain(previous).strip()
    if not cell:
        return bool(re.search(r"[^\W\d_]{3,}$", label))
    # A table may put both cm² and note 2 beside Model 5. Match a named entry in
    # the table to its definition, not every occurrence of the same raised digit.
    if cell == "th" and re.fullmatch(r"[A-Z][a-z]{2,}", label):
        return True
    words = set(definition.casefold().split())
    return any(w.casefold() in words for w in _LABEL_WORD.findall(label))


def _typographic_text(body: ContentNode, replacement: str, note: bool) -> ContentNode:
    if replacement == ".":
        # An identified citation after a price is still a citation.
        reference = _note_label(body, plain(body).strip(), note)
        return reference or Inline("span", children=(Inline("#text", "."), *body.children))
    return Inline("#text", replacement) if replacement else body


def mark_scripts(root: ContentNode, *, language: str = "") -> ContentNode:
    scripts = [n for n in _walk(root) if n.tag in SCRIPT_TAGS or is_math_node(n)]
    if not scripts:
        return root
    # Unlinked calls can be matched to a raised/lowered numbered definition (Anthropic
    # rate-limit table; Stack Overflow yield). A lone x² in the same prose stays math.
    typography = typography_marks(root, language)
    numbers = {plain(n).strip() for n in scripts if n.tag == "sup"}
    definitions = {
        m[1]: plain(n)
        for n in scripts
        if n.tag in {"sup", "sub"}
        and (m := _NOTE_DEFINITION.match(plain(n).strip()))
        and m[1] in numbers
    }

    def visit(node: ContentNode, note: bool, cell: str, display: bool) -> ContentNode:
        if is_math_node(node) and (source := tex(node)) is not None:
            return (
                (_atom(source) or node)
                if not display and node.attrs.get("display") not in {"block", "true"}
                else node
            )
        if not node.children:
            return node
        note = note or note_context(node)
        cell = node.tag if node.tag in {"td", "th"} else cell
        display = display or is_equation_table(node)
        style = typography.get(id(node))
        children: list[ContentNode] = []
        for child in node.children:
            call = False
            if child.tag == "sup" and children:
                definition = definitions.get(plain(child).strip())
                call = bool(definition and _note_call(children[-1], definition, cell=cell))
            children.append(visit(child, note or call, cell, display))
        if any(new is not old for new, old in zip(children, node.children, strict=True)):
            if node.tag == "semantics":
                # Presentation is the first child; annotations are alternate representations.
                children = [c for c in children if c.tag not in {"annotation", "annotation-xml"}]
            node = replace(node, children=tuple(children))
        if node.tag in {"sub", "sup"}:
            body = Inline("span", children=node.children)
            if style is not None:
                return _typographic_text(body, style, note)
            if (m := _NOTE_DEFINITION.match(plain(body).strip())) and m[1] in definitions:
                return body
            return replace(_script(node.tag, body, note=note), tag=node.tag)
        return _mathml(node) if node.tag in SCRIPT_TAGS else node

    return visit(root, False, "", False)
