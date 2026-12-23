"""Pages for rules that no recording reaches, each with the line of Python that proves the rule
fired.

usage: rules.py [NAME ...]      reads each page with today's Python and counts how often its rule
                              fires; exit 1 if one never does.
       record.py rules --to NEW-FOLDER      records them (into the set `tests` of that folder)

To add one: write `Rule(name, body, at, when)` at the end of RULES (rule_list.py). `at` is
"module: a piece of one source line" (it must be on one line only), `when` an expression in that
line's own names, tried just before the line runs. Then run `rules.py NAME` until it counts more
than 0.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import Any

import pages as sets
from rule_list import RULES, Rule

from hearth.engine.http_first import extract
from hearth.engine.snapshot.page import Node, Rect
from hearth.raw_resource import RawResource

HEARTH = Path(__file__).resolve().parents[2] / "src/hearth"


def html(rule: Rule) -> bytes:
    return (
        f"<!doctype html><html lang=en><head><title>Alder basin</title></head><body>"
        f"{rule.body}</body></html>"
    ).encode()


def _captured(snapshot: Any, body: str) -> Any:
    """As Chrome reports a page with scripts on: a box for all that shows, inline styles as
    computed ones, a noscript as one text."""
    raw = iter(re.findall(r"<noscript[^>]*>(.*?)</noscript>", body, re.S))
    count = iter(range(1, 10**6))

    def lay(node: Any, shown: bool) -> Any:
        at = next(count)
        if node.tag == "noscript" and "data-box" not in node.attrs:
            return replace(
                node, rect=None, backend_node_id=at, children=(Node("#text", text=next(raw)),)
            )
        if node.tag in {"head", "script", "style", "template"}:
            return replace(node, rect=None, backend_node_id=at)
        styles = {
            k.strip(): v.strip()
            for k, _, v in (x.partition(":") for x in node.attrs.get("style", "").split(";"))
            if k.strip() in {"position", "display", "opacity", "visibility"}
        }
        shown = shown and "hidden" not in node.attrs and styles.get("display") != "none"
        size = tuple(float(node.attrs.get(k, d)) for k, d in (("width", 640), ("height", 40)))
        return replace(
            node,
            rect=Rect(20.0, 20.0 * at, *size) if shown else None,
            styles=styles,
            backend_node_id=at,
            children=tuple(lay(c, shown) for c in node.children),
        )

    return replace(snapshot, root=lay(snapshot.root, True), scroll_size=(1280, 100_000))


def pages(names: tuple[str, ...] = ()) -> Iterator[sets.Page]:
    for rule in RULES:
        if names and rule.name not in names:
            continue
        url, headers = (
            f"https://site.example/{rule.name}",
            {"content-type": "text/html; charset=utf-8"},
        )
        for way in rule.ways:
            if way == "plain":
                yield f"rule-{rule.name}-plain", sets._plain(url, html(rule), headers)
            else:
                raw = RawResource(
                    url=url,
                    final_url=url,
                    status=200,
                    headers=headers,
                    body=html(rule),
                    fetched_at=sets.READ_AT,
                )
                yield (
                    f"rule-{rule.name}-chrome",
                    sets._drawn(_captured(extract.layout_free_snapshot(raw), rule.body), 4),
                )


def fired(rule: Rule, read: Callable[[], Any]) -> int:
    """How often the rule's line runs with its condition true while the page is read."""
    file, _, piece = rule.at.partition(": ")
    path = str(HEARTH / file)
    lines = [n for n, line in enumerate(Path(path).read_text().split("\n"), 1) if piece in line]
    if len(lines) != 1:
        raise SystemExit(f"{rule.name}: {piece!r} is on {len(lines)} lines of {file}")
    when, count = compile(rule.when, rule.name, "eval"), 0

    def line(frame: FrameType, event: str, _arg: object) -> Any:
        nonlocal count
        if event == "line" and frame.f_lineno == lines[0]:
            count += bool(eval(when, frame.f_globals, {**frame.f_locals}))  # noqa: S307 - our own text above
        return line

    sys.settrace(lambda frame, _event, _arg: line if frame.f_code.co_filename == path else None)
    try:
        read()
    finally:
        sys.settrace(None)
    return count


def main() -> None:
    names = tuple(sys.argv[1:])
    if unknown := {*names} - {r.name for r in RULES}:
        raise SystemExit(f"no rule {' '.join(sorted(unknown))}")
    never = []
    held = dict(pages(names))
    for rule in RULES:
        if names and rule.name not in names:
            continue
        found = {way: fired(rule, held[f"rule-{rule.name}-{way}"]) for way in rule.ways}
        print(
            f"{rule.name:36}",
            "  ".join(f"{way} {n}" for way, n in found.items()),
            "" if all(found.values()) else "  <- never on one of them",
            flush=True,
        )
        never += [rule.name] * (not any(found.values()))
    print(f"{len(names or RULES) - len(never)} rules fire; never: {' '.join(never) or 'none'}")
    sys.exit(bool(never))


if __name__ == "__main__":
    main()
