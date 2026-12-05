"""Identify what an article clock dates from its markup and the label beside it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Protocol

INLINE_LABEL_TAGS = {"#text", "a", "b", "em", "i", "label", "small", "span", "strong"}
_EVENT = re.compile(
    r"\b(?:events?|starts?|ends?|deadlines?|schedules?|scheduled|opening|registration)\b", re.I
)
_PUBLISHED = re.compile(r"\b(?:published|post[ -]date|entry[ -]date)\b", re.I)
_UPDATED = re.compile(r"\b(?:updated|modified)\b", re.I)
_LABEL = re.compile(
    r"(?:Published|Posted|(?P<rev>(?:Last )?(?:Updated|Modified)))(?: on)?(?:\s*:)?|"
    r"By [\w.'\u2019\-]+(?: [\w.'\u2019\-]+){0,5} on(?:\s*:)?",
    re.I,
)
_SCHEMA = re.compile(r"(?:https?://schema\.org/|schema:)?(datePublished|dateModified)\Z")


class Element(Protocol):
    @property
    def tag(self) -> str: ...
    @property
    def attrs(self) -> Mapping[str, str]: ...
    @property
    def text(self) -> str: ...
    @property
    def children(self) -> Sequence[Element]: ...


def clock_label(clock: Element, parent: Element | None, index: int | None = None) -> str:
    """Take the visible inline label immediately before the clock, stopping at any heading/field."""
    if parent is None:
        return ""
    children = parent.children
    if index is None:
        index = next((i for i, child in enumerate(children) if child is clock), 0)
    start = index
    while start and children[start - 1].tag in INLINE_LABEL_TAGS:
        start -= 1
    parts: list[str] = []
    for child in children[start:index]:
        nodes = [child]
        while nodes:
            node = nodes.pop()
            if (
                not getattr(node, "rect", True)
                or "hidden" in node.attrs
                or node.attrs.get("aria-hidden") == "true"
            ):
                continue
            if node.tag not in INLINE_LABEL_TAGS:
                parts.clear()
                continue
            if node.text.strip():
                parts.append(node.text.strip())
            nodes.extend(reversed(node.children))
    return " ".join(parts)


def _words(attrs: Mapping[str, str], *keys: str) -> str:
    names = " ".join(attrs.get(key, "") for key in keys)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", names.replace("_", " "))


def event_clock(clock: Element, parent: Element | None, label: str) -> bool:
    # Explicit event fields can also carry a generic template's publication class or microdata.
    context = (
        _words(parent.attrs, "class", "id") if parent and parent.tag in {"p", "span", "div"} else ""
    )
    names = _words(clock.attrs, "class", "id", "itemprop", "property", "aria-label")
    return bool(_EVENT.search(names) or _EVENT.search(context) or _EVENT.search(label))


def label_kind(label: str) -> str:
    match = _LABEL.fullmatch(label.strip())
    if not match:
        return ""
    return "updated" if match["rev"] else "published"


def split_clock_text(text: str) -> tuple[str, str]:
    match = _LABEL.match(text)
    if (
        match
        and match.end() < len(text)
        and (text[match.end()].isspace() or match[0].endswith(":"))
    ):
        return match[0].strip(), text[match.end() :].lstrip()
    return "", text


def clock_kind(clock: Element, parent: Element, label: str) -> str:
    attrs = clock.attrs
    properties = (attrs.get("itemprop", "") + " " + attrs.get("property", "")).split()
    if not properties and parent.tag in {"span", "p", "div"}:
        properties = (
            parent.attrs.get("itemprop", "") + " " + parent.attrs.get("property", "")
        ).split()
    if properties:
        kinds = {m[1] for p in properties if (m := _SCHEMA.fullmatch(p))}
        if len(kinds) != 1:
            return ""
        return "published" if "datePublished" in kinds else "updated"
    if kind := label_kind(label):
        return kind
    names = _words(attrs, "class", "id")
    pub, rev = bool(_PUBLISHED.search(names)), bool(_UPDATED.search(names))
    if pub != rev:
        return "published" if pub else "updated"
    return ""
