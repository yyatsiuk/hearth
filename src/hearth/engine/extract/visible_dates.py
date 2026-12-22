"""Dates in the rendered page's title block and its own document-information fields."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from itertools import pairwise
from urllib.parse import urlsplit

from hearth.engine.extract.article_time import (
    INLINE_LABEL_TAGS,
    clock_kind,
    clock_label,
    event_clock,
    label_kind,
    split_clock_text,
)
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.temporal import stated_period
from hearth.text.dates import parse_when, plausible

_HEADINGS = {"h1", "h2", "h3"}
_SKIP = {"aside", "nav", "pre", "code", "blockquote", "template", "script", "style", "head"}
_FOREIGN = re.compile(
    r"(?:^|[\s_-])(?:related|recommended|comments?|replies|sidebar|cards?)(?:$|[\s_-])", re.I
)
_BYLINE = re.compile(
    r"(?:^|[\s_-])(?:author|byline|(?:post|article)[_-](?:header|meta))(?:$|[\s_-])", re.I
)
_PAGE_FIELDS = re.compile(
    r"(?:^|[\s_-])(?:article[_-]footer|(?:article|page)[_-]metadata)(?:$|[\s_-])", re.I
)
_WEEKDAY = re.compile(r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+", re.I)
_CLOCK = re.compile(r"on (.+?) at \d{1,2}:\d{2}(?: [AP]M)?(?: [A-Z]{2,4})?\.?$", re.I)


def _names(node: Node) -> str:
    return node.attrs.get("class", "") + " " + node.attrs.get("id", "")


def _skip(node: Node) -> bool:
    if node.frame_url or node.tag in _SKIP:
        return True
    if (styles := node.styles) and (
        styles.get("display") == "none"
        or styles.get("opacity") == "0"
        or styles.get("visibility") in {"hidden", "collapse"}
    ):
        return True
    if not (attrs := node.attrs):
        return False
    return bool(
        "hidden" in attrs
        or attrs.get("aria-hidden") == "true"
        or attrs.get("role") in {"navigation", "complementary", "comment"}
        or _FOREIGN.search(_names(node))
    )


def _elements(root: Node) -> Iterator[tuple[Node, tuple[Node, ...]]]:
    pending: list[tuple[Node, tuple[Node, ...]]] = [(root, ())]
    while pending:
        node, parents = pending.pop()
        if node.tag == "#text" or (parents and _skip(node)):
            continue
        yield node, parents
        path = (*parents, node)
        pending.extend((c, path) for c in reversed(node.children) if c.tag != "#text")


def _text(node: Node) -> str:
    return " ".join(text_content(node).split())


def _shown_parts(node: Node, *, skip_links: bool = False) -> Iterator[str]:
    if not _skip(node) and not (skip_links and node.tag == "a"):
        if node.rect and node.text.strip():
            yield " ".join(node.text.split())
        for child in node.children:
            yield from _shown_parts(child, skip_links=skip_links)


def _day(text: str, lang: str = "") -> str:
    # A localized numeric clock states the viewer's day, which can precede its UTC date.
    if len(text) > 80:
        return ""
    if num := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
        if lang.casefold() != "en-us":
            return ""
        text = f"{num[3]}-{int(num[1]):02}-{int(num[2]):02}"
    text = _WEEKDAY.sub("", text, count=1)
    period = stated_period(text)
    return period.label if period and len(period.label) >= 7 else ""


def _near_heading(heading: Node, parents: tuple[Node, ...]) -> Iterator[tuple[Node, Node]]:
    # Cross a wrapper only while its last/first rendered child is still the title.
    for offset in (-1, 1):
        item = heading
        for parent in reversed(parents):
            siblings = [
                c for c in parent.children if c.rect and (c.tag != "#text" or c.text.strip())
            ]
            index = next((i for i, c in enumerate(siblings) if c is item), None)
            if index is None:
                break
            adjacent = index + offset
            if 0 <= adjacent < len(siblings):
                block = siblings[adjacent]
                article_header = parent.tag == "header" and any(a.tag == "article" for a in parents)
                if article_header and offset == 1:
                    # Inline label fragments can stand between the heading and its clock.
                    for sibling in siblings[adjacent:]:
                        if sibling.tag == "time":
                            if label_kind(clock_label(sibling, parent)):
                                block = sibling
                            break
                        if sibling.tag not in INLINE_LABEL_TAGS or any(
                            n.tag == "time" for n, _ in _elements(sibling)
                        ):
                            break
                if not _skip(block) and (
                    _BYLINE.search(_names(block))
                    or parent.tag == "hgroup"
                    or (article_header and any(n.tag == "time" for n, _ in _elements(block)))
                ):
                    yield block, parent
                break
            if parent.tag in {"article", "section", "main", "body"}:
                break
            item = parent


def _writer_credit(text: str) -> bool:
    name = text.partition(",")[0].split()
    if not 1 <= len(name) <= 6:
        return False
    return (
        (name[0].casefold() == "by" and len(name) > 1)
        or name[-1].casefold() in {"team", "staff", "editors"}
        or all(word[0].isupper() for word in name)
    )


def _time_field(node: Node, parent: Node, lang: str) -> Iterator[tuple[str, str]]:
    text = " ".join(_shown_parts(node))
    inside, value = split_clock_text(text)
    before = clock_label(node, parent)
    label = inside or before
    if not (day := _clock_day(node, lang, value)):
        return
    if event_clock(node, parent, before + " " + text):
        # Markdown loses the event marker. Remember just the conflicting labelled line.
        if label_kind(label):
            yield "event_datelines", " ".join(filter(None, (before, text)))
    elif kind := clock_kind(node, parent, label):
        yield kind, day


def _byline(block: Node, parent: Node, lang: str) -> Iterator[tuple[str, str]]:
    parts = list(_shown_parts(block))
    if sum(map(len, parts)) > 300:
        return
    # A headline or a nested story starts a new record even inside an apparent byline.
    if any(n.tag in _HEADINGS | {"article", "section"} for n, _ in _elements(block)):
        return
    typed = {"datePublished": "published", "dateModified": "updated"}
    for node, parents in _elements(block):
        if any(n.tag == "a" or "itemscope" in n.attrs for n in (*parents, node)):
            continue
        if node.tag == "time":
            container = parents[-1] if parents else parent
            yield from _time_field(node, container, _language((*parents, node), lang))
            continue
        kind = typed.get(node.attrs.get("itemprop", ""), "")
        if kind and any(child.tag == "time" for child, _ in _elements(node)):
            continue  # The enclosed clock's own event markers must be checked first.
        if kind and (day := _clock_day(node, _language((*parents, node), lang))):
            yield kind, day
    # An unlabelled day belongs to the article only in the writer credit, not in
    # a generic post header that might give the dates of the subject or an event.
    if not re.search(r"(?:^|[ _-])(?:byline|author)(?:$|[ _-])", _names(block), re.I):
        return
    if any(
        n.tag == "time" or n.attrs.get("itemprop") or "itemscope" in n.attrs
        for n, _ in _elements(block)
    ):
        return
    if (
        len(parts) == 2
        and _writer_credit(parts[0])
        and not any(n.tag == "a" for n, _ in _elements(block))
        and (day := _day(parts[-1], lang))
    ):
        yield "published", day
    elif parts and parts[0].casefold() == "written by":
        for part in _shown_parts(block, skip_links=True):
            if (match := _CLOCK.fullmatch(part)) and (day := _day(match[1], lang)):
                yield "published", day


def _clock_day(node: Node, lang: str, text: str | None = None) -> str:
    day = _day(" ".join(_shown_parts(node)) if text is None else text, lang)
    # Timestamps in UTC and visible local days may straddle midnight. A larger
    # difference is evidence against the numeric interpretation.
    if (
        day
        and (stamp := parse_when(node.attrs.get("datetime", "")))
        and (
            len(day) == len(stamp.day) == 10
            and abs((date.fromisoformat(day) - date.fromisoformat(stamp.day)).days) > 1
        )
    ):
        return ""
    return day


def _language(parents: tuple[Node, ...], default: str) -> str:
    return next((n.attrs["lang"] for n in reversed(parents) if "lang" in n.attrs), default)


def _footer_times(block: Node, lang: str) -> Iterator[tuple[str, str]]:
    for node, parents in _elements(block):
        if node.tag not in {"time", "local-time"} or not parents or not node.rect:
            continue
        if any(n.tag in {"article", "section", "a"} or "itemscope" in n.attrs for n in parents[1:]):
            continue
        parent = parents[-1]
        children = iter(parent.children)
        before: list[str] = []
        for child in children:
            if child is node:
                break
            before.extend(_shown_parts(child))
        if re.fullmatch(
            r"(?:This page was last modified on|Last updated(?: on)?):?", " ".join(before), re.I
        ) and (day := _clock_day(node, _language((*parents, node), lang))):
            yield "updated", day


def _document_fields(block: Node, title: str) -> Iterator[tuple[str, str]]:
    # Bind the definition list to the identifier in the document title before reading its date.
    for listing, _ in _elements(block):
        if listing.tag != "dl":
            continue
        fields = [
            (_text(a).rstrip(":"), b)
            for a, b in pairwise(c for c in listing.children if c.tag in {"dt", "dd"})
            if a.tag == "dt" and b.tag == "dd"
        ]
        if not any(
            re.fullmatch(r"[A-Z]{2,8}", k)
            and re.fullmatch(r"\d+", (v := _text(n)))
            and re.search(r"\b" + re.escape(f"{k} {v}") + r"\b", title, re.I)
            for k, n in fields
        ):
            continue
        for key, value in fields:
            if key.casefold() == "published":
                for time, _ in _elements(value):
                    if (
                        time.tag == "time"
                        and time.rect
                        and (day := _day(" ".join(_shown_parts(time))))
                    ):
                        yield "published", day


def _linked_fields(panel: Node, entry: Node, title: str, lang: str) -> Iterator[tuple[str, str]]:
    # A record can put its identifier and attribution fields in a compact sidebar.
    # Their labels and values must be siblings of that same identifier.
    nodes = [
        c
        for c in panel.children
        if c.rect and c.tag != "br" and (c.tag != "#text" or c.text.strip())
    ]
    pairs = list(pairwise(nodes))
    if not any(
        b is entry and a.tag == "strong" and re.search(r"\b(?:entry|record|id):$", _text(a), re.I)
        for a, b in pairs
    ):
        return
    for label, value in pairs:
        if label.tag != "strong" or value.tag != "span" or _skip(value):
            continue
        match = re.fullmatch(r"(?:(.+) )?(Published Date|Last Modified):", _text(label), re.I)
        if not match or (
            match[1]
            and not title.startswith(match[1].casefold() + " ")
            and not title.startswith(match[1].casefold() + "-")
        ):
            continue
        if day := _day(" ".join(_shown_parts(value)), lang):
            yield ("published" if match[2].casefold() == "published date" else "updated"), day


def _foreign_section(parents: tuple[Node, ...], ancestors: tuple[Node, ...]) -> bool:
    for node in reversed(parents):
        if any(node is a for a in ancestors):
            return False
        if node.tag in {"article", "section", "aside", "a"} or "itemscope" in node.attrs:
            return True
        if any(c.tag in _HEADINGS for c in node.children):
            return True
    return True


def _titles(snapshot: PageSnapshot, title: str) -> set[str]:
    titles = set(re.split(r"\s+[|\u2013\u2014-]\s+|:\s+", title)) | {title}
    head = next((n for n in walk(snapshot.root) if n.tag == "head"), None)
    if head:
        og = {
            n.attrs.get("content", "").strip().casefold()
            for n in walk(head)
            if n.tag == "meta" and n.attrs.get("property") == "og:title"
        }
        if specific := titles & og:
            titles = specific
    return titles


def _matches_heading(node: Node, titles: set[str], title: str, url: str) -> bool:
    heading = _text(node).casefold()
    if not heading or any(
        c.tag == "a"
        and (href := c.attrs.get("href"))
        and href.partition("#")[0] not in {"", url.partition("#")[0]}
        for c, _ in _elements(node)
    ):
        return False
    named = "p-name" in node.attrs.get("class", "").split()
    return heading in titles or (named and title.startswith(heading + " "))


def _record_identifier(snapshot: PageSnapshot, title: str) -> str:
    try:
        last = urlsplit(snapshot.final_url).path.rstrip("/").rsplit("/", 1)[-1].upper()
    except ValueError:
        return ""
    # Match the entire record key in both the permalink and title; simple numbers
    # and product names are shared across too many unrelated records.
    if re.fullmatch(r"[A-Z]{2,10}-\d{4}-\d+", last) and re.search(
        r"\b" + re.escape(last.casefold()) + r"\b", title
    ):
        return last
    return ""


def visible_dates(snapshot: PageSnapshot) -> dict[str, str]:
    """Harvest independently of the chosen Markdown view, keeping only uncontested fields."""
    title = " ".join(snapshot.title.casefold().split())
    titles = _titles(snapshot, title)
    record = _record_identifier(snapshot, title)
    headings: list[tuple[Node, tuple[Node, ...]]] = []
    panels: list[tuple[Node, tuple[Node, ...]]] = []
    found: list[tuple[str, str]] = []
    lang = ""
    for node, parents in _elements(snapshot.root):
        if node.tag == "html":
            lang = node.attrs.get("lang", "")
        if (
            node.tag in _HEADINGS
            and node.rect
            and not any(a.tag == "a" for a in parents)
            and _matches_heading(node, titles, title, snapshot.final_url)
        ):
            headings.append((node, parents))
        if _PAGE_FIELDS.search(_names(node)):
            panels.append((node, parents))
        if record and node.tag == "a" and parents and _text(node) == record:
            found.extend(_linked_fields(parents[-1], node, title, _language(parents, lang)))
        if "document-information" in node.attrs.get("class", "").split():
            found.extend(_document_fields(node, title))
    if len(headings) == 1:
        heading, ancestors = headings[0]
        for neighbor, parent in _near_heading(heading, ancestors):
            found.extend(_byline(neighbor, parent, lang))
        for panel, parents in panels:
            # A field on another section, card or article belongs to that record.
            scopes = [n for n in parents if n.tag in {"article", "main", "section"}]
            if (
                scopes
                and any(scopes[-1] is a for a in ancestors)
                and not _foreign_section(parents, ancestors)
            ):
                found.extend(_footer_times(panel, _language(parents, lang)))
    result = {}
    for kind in ("published", "updated"):
        values = {value for key, value in found if key == kind}
        if len(values) == 1:
            day = values.pop()
            if (stamp := parse_when(day)) and plausible(stamp, snapshot.captured_at):
                result["visible_" + kind] = day
    if events := [line for key, line in found if key == "event_datelines"]:
        result["event_datelines"] = "\n".join(events)
    return result
