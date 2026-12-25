"""Raw data dumped into a visible element: a JSON document or markup source shown as text.

Some pages put a whole API response (one gave 343,000 characters) or a page's HTML source in a
visible element. It is not prose and it fills a reader's context. One short line says what was
left out, how long it was and that full mode keeps it. Code, preformatted text and text areas are
never touched, and neither is a page that is itself the document: those are read as typed data
elsewhere.
"""

import json
import re
from dataclasses import replace
from typing import Any

from hearth.engine.content import ContentNode, Inline, plain

# A reply, a config or a page source is thousands of characters; short JSON in a sentence is not.
_MIN_CHARS = 2000
_KEPT = frozenset({"pre", "code", "textarea", "script", "style"})
_TAG = re.compile(r"</?[A-Za-z][^<>]{0,300}>")
# Markup is source, not prose, when its tags are most of the characters (and not a few inline ones).
_MARKUP_SHARE = 0.4
_MIN_TAGS = 20
# A page that is itself the document has next to no other text (a title at most).
_BARE_PAGE = 80
# Where the parser of Python 3.12 and 3.13 gives up. That of 3.14 goes on for as long as its stack
# lasts, so the same page would be described in two ways.
_DEEPEST = 10_000


def _parsed(body: str) -> Any:
    """The JSON value, or RecursionError for one inside the other as on Python 3.12 and 3.13.

    Only the first item of each level is followed. Looking at every item took longer than parsing a
    5 MB record, and nesting that a later item hides only changes the words of the note.
    """
    value = inner = json.loads(body)
    for _ in range(_DEEPEST):
        if not inner or not isinstance(inner, dict | list):
            return value
        inner = next(iter(inner.values() if isinstance(inner, dict) else inner))
    raise RecursionError("JSON nested too deep")


def _json_kind(text: str) -> str | None:
    body = text.strip()
    if not body or body[0] not in "{[" or body[-1] not in "}]":
        return None
    try:
        value = _parsed(body)
    except ValueError:
        return None
    except RecursionError:
        # A page can nest brackets past the parser's limit; that must not end the read.
        return "JSON data nested too deep to parse"
    if isinstance(value, dict):
        return f"a JSON object with {len(value):,} keys"
    if isinstance(value, list):
        return f"a JSON array of {len(value):,} items"
    return None


_JSON_START = re.compile(r'\s*(?:\{\s*"|\[\s*\{\s*")')
_JSON_KEY = re.compile(r'"\w{1,60}"\s*:')
_MIN_KEYS = 20


def _cut_json_kind(text: str) -> str | None:
    # A response cut off by the page (a text node cannot be longer than its source) never
    # parses, yet it is still a record: it opens as an object and is full of `"key":`.
    if _JSON_START.match(text) and len(_JSON_KEY.findall(text)) >= _MIN_KEYS:
        return "JSON data (cut off)"
    return None


def _markup_kind(text: str) -> str | None:
    tags = _TAG.findall(text)
    if len(tags) >= _MIN_TAGS and sum(map(len, tags)) >= _MARKUP_SHARE * len(text):
        return "markup source"
    return None


def describe(text: str) -> str | None:
    """The line that replaces a dump of data, or None when the text is not one."""
    if len(text) < _MIN_CHARS:
        return None
    kind = _json_kind(text) or _markup_kind(text) or _cut_json_kind(text)
    if kind is None:
        return None
    return f"Left out: {kind}, {len(text.strip()):,} characters (mode full keeps it)."


def _found(node: ContentNode, out: dict[int, tuple[str, int]]) -> None:
    if node.tag in _KEPT:
        return
    if node.tag == "#text":
        if line := describe(node.text):
            out[id(node)] = (line, len(node.text.strip()))
        return
    for child in node.children:
        _found(child, out)


def _rewrite(node: ContentNode, lines: dict[int, str]) -> ContentNode:
    if id(node) in lines:
        return Inline("#text", lines[id(node)])
    if not node.children or node.tag in _KEPT:
        return node
    children = tuple(_rewrite(child, lines) for child in node.children)
    if all(new is old for new, old in zip(children, node.children, strict=True)):
        return node
    return replace(node, children=children)


def mark_dumps(root: ContentNode) -> ContentNode:
    """`root` with each dumped JSON or markup text node replaced by a line saying what it was."""
    found: dict[int, tuple[str, int]] = {}
    _found(root, found)
    if not found:
        return root
    total = len(plain(root).strip())
    lines = {i: line for i, (line, size) in found.items() if total - size > _BARE_PAGE}
    return _rewrite(root, lines) if lines else root
