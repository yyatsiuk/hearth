"""Documentation editor fields (<textarea>, contenteditable) vs ordinary form inputs.

An editable field holding example code inside documentation (pkg.go.dev playground
<textarea>, CodeMirror 6 <div class="cm-content" contenteditable="true">) is promoted to a
<pre> code block. Search boxes, comment boxes, reply composers and feedback forms stay out
of page content.
"""

from __future__ import annotations

import re
from dataclasses import replace

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk

# Maximum textarea text captured from CDP textValue; avoids keeping multi-megabyte drafts.
MAX_TEXTAREA_CHARS = 200_000

_LANG_CLASS = re.compile(r"(?:^|\s)(?:language|lang)-([\w+.-]+)")
_BRUSH_CLASS = re.compile(r"\bbrush\s*:\s*([\w+.-]+)", re.IGNORECASE)
_CAMEL_CASE = re.compile(r"(?<=[a-z])(?=[A-Z])")

# SyntaxHighlighter (Alex Gorbatchev) container option classes that are not languages.
_SH_OPTIONS = frozenset(
    {
        "syntaxhighlighter",
        "nogutter",
        "gutter",
        "collapsed",
        "collapse",
        "printable",
        "light",
        "smart-tabs",
        "toolbar",
        "auto-links",
        "html-script",
        "printing",
        "source",
        "showcolumns",
    }
)

# Form-field words that identify user input fields rather than documentation code examples.
_FORM_WORDS = frozenset(
    {
        "search",
        "searchbox",
        "query",
        "comment",
        "comments",
        "reply",
        "message",
        "feedback",
        "note",
        "notes",
        "bio",
        "description",
        "address",
        "email",
        "subject",
        "review",
        "reason",
        "prompt",
        "chat",
        "post",
        "contact",
        "support",
        "ticket",
        "survey",
        "report",
        "password",
        "login",
        "signin",
        "signup",
        "captcha",
        "token",
        "secret",
        "newsletter",
        "subscribe",
    }
)
_CODE_FIELD_WORDS = frozenset(
    {
        "code",
        "snippet",
        "example",
        "playground",
        "editor",
        "source",
        "program",
        "script",
        "sandbox",
    }
)
_CODE_EDITOR_CLASSES = frozenset(
    {
        "cm-content",
        "ace_content",
        "view-lines",
        "prism-editor",
        "code-editor",
        "code-input",
        "playground-editor",
    }
)
_EDITOR_ANCESTOR_CLASSES = frozenset(
    {"codemirror", "cm-editor", "monaco-editor", "ace_editor", "prism-editor"}
)
_RICH_TEXT_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote"})
_STUB_TEXTS = frozenset({"loading...", "loading", "loading…"})


def _words(value: str) -> set[str]:
    spaced = _CAMEL_CASE.sub(" ", value)
    return {part.lower() for part in re.split(r"[^a-zA-Z0-9]+", spaced) if part}


def language_from_attrs(attrs: object) -> str:
    """Extract a declared code language from an element's attributes, or ''."""
    get = getattr(attrs, "get", lambda *_a: "")
    for key in ("data-code-lang", "data-language", "data-lang"):
        if value := str(get(key, "")).strip():
            return value
    classes = str(get("class", ""))
    if match := _LANG_CLASS.search(classes):
        return match[1]
    if brush := _BRUSH_CLASS.search(classes):
        return brush[1].lower()
    tokens = classes.split()
    lowered = [t.lower() for t in tokens]
    if "syntaxhighlighter" in lowered:
        for token in tokens:
            low = token.lower()
            if low not in _SH_OPTIONS and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_+#.-]*", token):
                return low
    if "sourcecode" in lowered:
        for token in tokens:
            low = token.lower()
            if low != "sourcecode" and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_+#.-]*", token):
                return low
    return ""


def is_editor_ancestor(node: Node) -> bool:
    if "class" not in node.attrs:  # asked of every element: most have no class
        return False
    tokens = {t.lower() for t in node.attrs.get("class", "").split() if t}
    return bool(tokens & _EDITOR_ANCESTOR_CLASSES)


def _has_form_signal(node: Node) -> bool:
    if "placeholder" in node.attrs or "required" in node.attrs:
        return True
    return any(
        bool(_words(node.attrs.get(attr, "")) & _FORM_WORDS)
        for attr in ("name", "id", "aria-label", "class")
    )


def is_ordinary_form(node: Node) -> bool:
    """Whether a <form> looks like a user-submission form (search, comment, feedback)."""
    if node.tag != "form":
        return False
    if _words(node.attrs.get("class", "") + " " + node.attrs.get("id", "")) & _FORM_WORDS:
        return True
    if node.attrs.get("action"):
        return True
    return any(
        (c.tag == "input" and c.attrs.get("type", "").lower() in {"submit", "search"})
        or (c.tag == "button" and c.attrs.get("type", "").lower() == "submit")
        for c in walk(node)
    )


def textarea_text(node: Node) -> str:
    """Live or initial text of a <textarea> (CDP textValue takes precedence over DOM children)."""
    return node.input_value if node.input_value is not None else text_content(node)


def is_code_textarea(node: Node, *, in_form: bool, in_code: bool) -> bool:
    """A documentation <textarea> holding example code, distinct from ordinary form inputs."""
    if node.tag != "textarea" or in_code:
        return False
    stripped = textarea_text(node).strip()
    if not stripped or stripped.lower() in _STUB_TEXTS or _has_form_signal(node):
        return False
    code_markers = bool(
        language_from_attrs(node.attrs)
        or (
            _words(" ".join(node.attrs.get(k, "") for k in ("class", "id", "aria-label")))
            & _CODE_FIELD_WORDS
        )
    )
    if in_form and not code_markers:
        return False
    if code_markers or ("readonly" in node.attrs and "\n" in stripped):
        return True
    return node.attrs.get("spellcheck", "").lower() == "false" and (
        node.styles.get("white-space") in {"pre", "pre-wrap"} or "\n" in stripped
    )


def promote_textarea(node: Node) -> Node:
    attrs = dict(node.attrs)
    if lang := language_from_attrs(node.attrs):
        attrs["data-code-lang"] = lang
    return Node(
        tag="pre",
        attrs=attrs,
        rect=node.rect,
        styles=node.styles,
        children=(Node("#text", text=textarea_text(node), rect=node.rect),),
    )


def _is_contenteditable(node: Node) -> bool:
    return "contenteditable" in node.attrs and node.attrs["contenteditable"].strip().lower() in {
        "",
        "true",
        "plaintext-only",
    }


def is_code_contenteditable(node: Node, *, in_form: bool, in_code: bool) -> bool:
    """An editable documentation code surface (CodeMirror 6, Ace, playground), not a comment box."""
    if not _is_contenteditable(node) or in_code or not text_content(node).strip():
        return False
    if _has_form_signal(node) or any(
        child.tag in _RICH_TEXT_TAGS for child in walk(node) if child is not node
    ):
        return False
    tokens = {t.lower() for t in node.attrs.get("class", "").split() if t}
    if (tokens & _CODE_EDITOR_CLASSES) or language_from_attrs(node.attrs):
        return True
    if in_form:
        return False
    code_hint = bool(
        _words(" ".join(node.attrs.get(k, "") for k in ("class", "id", "aria-label")))
        & _CODE_FIELD_WORDS
    )
    return node.attrs.get("spellcheck", "").lower() == "false" and (
        code_hint or node.styles.get("white-space") in {"pre", "pre-wrap"}
    )


def is_form_contenteditable(node: Node, *, in_form: bool) -> bool:
    """An ordinary contenteditable input widget (comment/reply/search box), not page content."""
    if not _is_contenteditable(node):
        return False
    return _has_form_signal(node) or (in_form and node.attrs.get("role", "").lower() == "textbox")


def promote_contenteditable(node: Node) -> Node:
    attrs = dict(node.attrs)
    attrs.pop("contenteditable", None)
    if lang := language_from_attrs(node.attrs):
        attrs["data-code-lang"] = lang
    return replace(node, tag="pre", attrs=attrs)
