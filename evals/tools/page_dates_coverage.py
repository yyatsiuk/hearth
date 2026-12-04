"""How many stored HTML captures carry a publication or last-change date.

Re-reads each HTML case's stored snapshot exactly as `hearth eval run --offline` does and
counts the documents whose `meta` has `published_time`, `modified_time`, either, and
`http_last_modified`, per category. It reads only `Document.meta`, so the same file measures any revision:

    uv run python evals/tools/page_dates_coverage.py              # this checkout
    PYTHONPATH=<other checkout>/src uv run python evals/tools/page_dates_coverage.py

`--evidence` prints, for each case with a date, the values extracted next to where the page
states them (JSON-LD, meta tags, microdata, the Last-Modified header and date-like lines of
the Markdown), for checking by hand. It needs a revision with `hearth.engine.extract.page_dates`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from hearth.config import paths
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.evalkit.cases import Case, load_cases
from hearth.evalkit.runner import replay

_BYLINE = re.compile(
    r"\b(?:(?:19|20)\d\d[-/.]\d{1,2}[-/.]\d{1,2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? (?:19|20)\d\d|"
    r"\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* (?:19|20)\d\d|"
    r"(?:19|20)\d\d年\d{1,2}月\d{1,2}日)"
)


def _html_cases(cases: tuple[Case, ...], root: Path) -> list[Case]:
    chosen = []
    for case in cases:
        manifest = root / "snapshots" / f"{case.id}.capture.json"
        if manifest.exists() and json.loads(manifest.read_text())["kind"] == "snapshot":
            chosen.append(case)
    return chosen


def coverage(cases: list[Case], root: Path) -> dict[str, Counter[str]]:
    table: dict[str, Counter[str]] = {}
    for case in cases:
        meta = replay(case, root).meta
        row = table.setdefault(case.category, Counter())
        row["pages"] += 1
        row["published"] += "published_time" in meta
        row["modified"] += "modified_time" in meta
        row["either"] += "published_time" in meta or "modified_time" in meta
        row["server"] += "http_last_modified" in meta
    return table


def print_table(table: dict[str, Counter[str]]) -> None:
    total: Counter[str] = Counter()
    print("| Category | Pages | Published | Modified | Either | http_last_modified |")
    print("|---|---|---|---|---|---|")
    for category in sorted(table):
        row = table[category]
        total.update(row)
        print(
            f"| {category} | {row['pages']} | {row['published']} | {row['modified']} | {row['either']} | {row['server']} |"
        )
    print(
        f"| all | {total['pages']} | {total['published']} | {total['modified']} | {total['either']} | {total['server']} |"
    )


def _stated(snapshot: PageSnapshot) -> list[str]:
    from hearth.engine.extract import page_dates as pd  # noqa: PLC0415
    from hearth.engine.extract.structured_data import ld_documents, ld_items  # noqa: PLC0415

    lines = []
    names = set(pd.PUBLISHED_META + pd.MODIFIED_META)
    for node in walk(snapshot.root):
        attrs = node.attrs
        key = (attrs.get("property") or attrs.get("name") or attrs.get("http-equiv") or "").lower()
        if node.tag == "meta" and key in names:
            lines.append(f"meta {key} = {attrs.get('content', '')!r}")
        prop = attrs.get("itemprop", "")
        if prop in {"datePublished", "dateCreated", "dateModified"}:
            value = attrs.get("datetime") or attrs.get("content")
            lines.append(f"microdata <{node.tag} itemprop={prop}> = {value!r}")
        if node.tag == "time" and "pubdate" in attrs:
            lines.append(f"<time pubdate> = {attrs.get('datetime')!r}")
        if node.tag == "script" and "ld+json" in attrs.get("type", "").lower():
            for document in ld_documents(["".join(n.text for n in walk(node))]):
                for item in ld_items(document):
                    dates = {
                        k: item[k]
                        for k in ("datePublished", "dateCreated", "dateModified")
                        if k in item
                    }
                    if dates:
                        lines.append(f"json-ld {item.get('@type')} {dates}")
    if "last-modified" in snapshot.headers:
        lines.append(f"header Last-Modified = {snapshot.headers['last-modified']!r}")
    return lines


def evidence(cases: list[Case], root: Path) -> None:
    from hearth.engine.extract.page_dates import page_dates  # noqa: PLC0415

    for case in cases:
        document = replay(case, root)
        if not {"published_time", "modified_time", "http_last_modified"} & document.meta.keys():
            continue
        snapshot = PageSnapshot.load(root / "snapshots" / f"{case.id}.json.zst")
        urls = (snapshot.url, snapshot.final_url, document.meta.get("canonical", ""))
        dates = page_dates(snapshot.root, snapshot.headers, snapshot.captured_at, urls)
        print(f"## {case.id}  (read {snapshot.captured_at:%Y-%m-%d %H:%M} UTC)")
        print(
            f"  extracted: published={document.meta.get('published_time')} "
            f"[{dates.published_from}] modified={document.meta.get('modified_time')} "
            f"[{dates.modified_from}] http_last_modified={document.meta.get('http_last_modified')}"
        )
        for line in _stated(snapshot):
            print(f"  stated: {line[:160]}")
        bylines = [m.group(0) for m in _BYLINE.finditer(document.markdown[:4000])][:3]
        print(f"  markdown dates (first 4,000 chars): {bylines}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=Path("evals/cases"))
    parser.add_argument("--evidence", action="store_true")
    args = parser.parse_args()
    root = paths().evals
    cases = _html_cases(load_cases(args.cases), root)
    if args.evidence:
        evidence(cases, root)
    else:
        print_table(coverage(cases, root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
