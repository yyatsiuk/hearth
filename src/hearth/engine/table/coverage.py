"""Tell the caller when the visible page proves more rows exist."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import unquote

from hearth.engine.extract.drawn_tables import (
    empty_table,
    header_row,
    indexed_window_row,
    is_table,
    own_hidden,
    table_rows,
)
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, subtree_stats
from hearth.text.links import clean_url

_NUMBER = r"[0-9][0-9,]{0,10}"
_RANGE = re.compile(
    rf"(?:showing\s+)?({_NUMBER})\s*(?:to|[-\u2013\u2014])\s*({_NUMBER})"
    rf"\s+of\s+({_NUMBER})(?:\s+(?:rows|entries|items|results))?",
    re.I,
)
_FETCHED = re.compile(rf"Fetched\s+({_NUMBER})\s+of\s+({_NUMBER})\s+total rows\.?", re.I)
_NEXT = re.compile(
    r"(?:go to )?next page|(?:load|show) more(?: (?:results|items|articles|jobs))?", re.I
)
_EMPTY_BENCHMARK = "no benchmark data available"
_SKIP = frozenset({"head", "script", "style", "template", "noscript", "svg", "footer"})
_SKIP_ROLES = frozenset({"banner", "contentinfo", "dialog", "alertdialog"})
_MAX_NOTICES = 3
_PAGER_HINT = "; use the source pager or filter for the rest"


@dataclass(frozen=True, slots=True)
class _Coverage:
    count: int
    label: str
    total: int | None
    windowed: bool = False


def _drawn(element: Node) -> bool:
    if element.rect is None:
        return False
    styles = element.styles
    return not styles or (
        styles.get("visibility") not in {"hidden", "collapse"} and styles.get("opacity") != "0"
    )


def _walk(root: Node) -> Iterator[tuple[Node, tuple[Node, ...]]]:
    pending: list[tuple[Node, tuple[Node, ...]]] = [(root, ())]
    while pending:
        node, parents = pending.pop()
        if (
            node.tag in _SKIP
            or (node.attrs and node.attrs.get("role") in _SKIP_ROLES)
            or own_hidden(node)
        ):
            continue
        styles = node.styles
        if styles and (styles.get("display") == "none" or styles.get("opacity") == "0"):
            continue
        yield node, parents
        if node.children:
            below = (*parents[-5:], node)  # one tuple for all the children
            pending.extend((child, below) for child in node.children[::-1])


def _number(value: str) -> int | None:
    return (
        int(value.replace(",", ""))
        if re.fullmatch(r"[0-9,]{1,11}", value) and value.strip(",")
        else None
    )


def _table_count(node: Node) -> _Coverage:
    rows = tuple(row for row in table_rows(node) if _drawn(row))
    headers = sum(header_row(row) for row in rows)
    total = _number(node.attrs.get("aria-rowcount", ""))
    count = sum(not header_row(row) and subtree_stats(row).stripped > 0 for row in rows)
    windowed = node.tag == "table" and sum(indexed_window_row(row) for row in rows) >= 2
    return _Coverage(count, "rows", max(0, total - headers) if total else None, windowed)


def _list_count(node: Node) -> _Coverage:
    items = tuple(
        child
        for child in node.children
        if (child.tag == "li" or child.attrs.get("role") == "listitem")
        and _drawn(child)
        and subtree_stats(child).stripped > 0
    )
    totals = {_number(child.attrs.get("aria-setsize", "")) for child in items}
    return _Coverage(len(items), "items", totals.pop() if len(totals) == 1 else None)


def _in_navigation(parents: tuple[Node, ...]) -> bool:
    return any(n.tag == "nav" or n.attrs.get("role") == "navigation" for n in parents)


def _is_list(node: Node) -> bool:
    return node.tag in {"ul", "ol"} or node.attrs.get("role") in {"list", "feed"}


def _control(node: Node) -> bool:
    if (
        (node.tag not in {"a", "button"} and node.attrs.get("role") not in {"button", "link"})
        or "disabled" in node.attrs
        or node.attrs.get("aria-disabled") == "true"
    ):
        return False
    label = node.attrs.get("aria-label") or " ".join(text_content(node).split())
    return bool(
        _NEXT.fullmatch(label)
        or "next" in node.attrs.get("rel", "").lower().split()
        or (label.lower() == "next" and node.attrs.get("aria-controls"))
    )


def _section_jump(node: Node, page_url: str, anchors: set[str]) -> bool:
    # Single-page manuals use rel=next for chapter links. A jump to an existing
    # anchor doesn't page a nearby list; hash-based result pagers can still qualify.
    href = node.attrs.get("href", "")
    if "#" not in href or node.attrs.get("aria-controls"):
        return False
    target = clean_url(href, page_url)
    if not target:
        return False
    address, _, fragment = target.partition("#")
    return address == page_url.partition("#")[0] and unquote(fragment) in anchors


def _related(
    node: Node, parents: tuple[Node, ...], collections: dict[int, tuple[Node, _Coverage]]
) -> int | None:
    names = node.attrs.get("aria-controls", "").split()
    if names:
        matches = [key for key, (item, _) in collections.items() if item.attrs.get("id") in names]
        return matches[0] if len(matches) == 1 else None
    # The pager and collection must have a nearby common wrapper. Avoid treating
    # a top-level site's Next link as a pager for whichever table happens to be present.
    branch = node
    for parent in reversed(parents[-4:]):
        if parent.tag in {"body", "html", "#document"} or parent.attrs.get("role") == "navigation":
            break
        matches = [
            id(item)
            for sibling in parent.children
            if sibling is not branch
            for item, _ in _walk(sibling)
            if id(item) in collections
        ]
        if matches:
            return matches[0] if len(matches) == 1 else None
        branch = parent
    return None


def _notice(counts: _Coverage, paged: bool) -> str:
    noun = counts.label.removesuffix("s") if counts.count == 1 else counts.label
    if counts.total is not None:
        message = f"{counts.count:,} of {counts.total:,} {counts.label} captured"
    else:
        message = f"{counts.count:,} {noun} captured; total unknown"
    return message + (
        _PAGER_HINT if paged else "; open the source and scroll or filter for the rest"
    )


def drawing_warnings(root: Node, page_url: str) -> tuple[str, ...]:
    page_url = clean_url(page_url) or page_url
    collections: dict[int, tuple[Node, _Coverage]] = {}
    controls, ranges = [], []
    anchors: set[str] = set()
    empty = False
    for node, parents in _walk(root):
        if anchor := node.attrs.get("id"):
            anchors.add(anchor)
        if node.tag == "a" and (name := node.attrs.get("name")):
            anchors.add(name)
        if not _drawn(node):
            continue
        if is_table(node) and node.attrs.get("role") not in {"none", "presentation"}:
            coverage = _table_count(node)
            collections[id(node)] = (node, coverage)
            empty |= not coverage.count and (bool(coverage.total) or empty_table(node))
        elif _is_list(node) and not _in_navigation(parents):
            if (coverage := _list_count(node)).count:
                collections[id(node)] = (node, coverage)
        elif _control(node):
            controls.append((node, parents))
        elif node.tag in {"p", "output"} or node.attrs.get("role") == "status":
            if (match := _FETCHED.fullmatch(" ".join(text_content(node).split()))) is not None:
                ranges.append((node, parents, match))
        elif node.tag == "#text":
            value = node.text.strip()
            empty |= value.casefold().rstrip(".") == _EMPTY_BENCHMARK
            if len(value) < 90 and (match := _RANGE.fullmatch(value)):
                ranges.append((node, parents, match))
    paged = {
        key
        for node, parents in controls
        if not _section_jump(node, page_url, anchors)
        and (key := _related(node, parents, collections)) is not None
    }
    return _notices(collections, paged, _range_totals(ranges, collections), empty)


def _notices(
    collections: dict[int, tuple[Node, _Coverage]],
    paged: set[int],
    totals: dict[int, int],
    empty: bool,
) -> tuple[str, ...]:
    notices = (
        [INCOMPLETE + "Table not captured; open the source to inspect the data"] if empty else []
    )
    for key, (_, counts) in collections.items():
        if not counts.count:
            continue
        total = counts.total if counts.total is not None else totals.get(key)
        if (total is not None and counts.count < total) or (
            total is None and (key in paged or counts.windowed)
        ):
            notice = _notice(
                _Coverage(counts.count, counts.label, total),
                key in paged or (key in totals and not counts.windowed),
            )
            if notice not in notices:
                notices.append(notice)
    shown = notices[:_MAX_NOTICES]
    # Keep distinct counts, with one instruction after the last paged collection.
    last_paged = max((i for i, line in enumerate(shown) if line.endswith(_PAGER_HINT)), default=-1)
    return tuple(
        line.removesuffix(_PAGER_HINT) if i < last_paged else line for i, line in enumerate(shown)
    )


def _range_totals(
    ranges: list[tuple[Node, tuple[Node, ...], re.Match[str]]],
    collections: dict[int, tuple[Node, _Coverage]],
) -> dict[int, int]:
    totals: dict[int, int] = {}
    for node, parents, match in ranges:
        if (key := _related(node, parents, collections)) is None:
            continue
        counts = collections[key][1]
        if match.re is _FETCHED:
            received, total = (_number(value) for value in match.groups())
            if received and total and counts.windowed and counts.count <= received <= total:
                totals[key] = total
            continue
        first, last, total = (_number(value) for value in match.groups())
        if first and last and total and first <= last <= total and last - first + 1 == counts.count:
            totals[key] = total
    return totals
