"""Check focused replies against stored pages, offline.

    uv run python evals/tools/focused_reads.py [--pages DIR] [--public-only] [--only ID,ID] [--show ID]

Public cases are in `evals/focused-reads/cases.yaml`. An optional cases.yaml beside the
stored pages holds private cases. Each renders stored Document JSON with its question,
as `scrape --query` prints it, for `kind: batch` as
`batch-scrape --query` prints those pages in order, or, for `kind: evidence`, as the
`evidence` reply built from those pages in order. A case passes when every needle is in
the reply, no `absent` string is, and the reply is at most `max_reply` characters. The
pages are third-party content: they live in ~/.hearth/evals/focused-reads, written with
`hearth scrape <url> --no-fallback --json > <page>.json`, and are never committed. A page
with a rendered snapshot beside it (`<page>.json.zst`) is read again from the snapshot.
For evidence with search snippets, `search` names a stored SearchResponse JSON file beside
the pages. Exits 1 when a case fails or a capture is missing.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from hearth.answers.evidence.compose import render as render_evidence
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.output.batch import render_batch
from hearth.output.document import render_document

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "focused-reads" / "cases.yaml"
PAGES = Path.home() / ".hearth" / "evals" / "focused-reads"


@dataclass(frozen=True)
class Case:
    id: str
    pages: tuple[str, ...]
    query: str
    needles: tuple[str, ...]
    max_reply: int
    absent: tuple[str, ...] = ()
    kind: str = "scrape"
    max_chars: int | None = None
    search: str | None = None


def load_cases(path: Path = CASES) -> list[Case]:
    raw = yaml.safe_load(path.read_text())
    return [
        Case(
            id=item["id"],
            pages=tuple(item["pages"]),
            query=" ".join(item["query"].split()),
            needles=tuple(item["needles"]),
            max_reply=int(item["max_reply"]),
            absent=tuple(item.get("absent", ())),
            kind=item.get("kind", "scrape"),
            max_chars=int(item["max_chars"]) if "max_chars" in item else None,
            search=item.get("search"),
        )
        for item in raw
    ]


def _document(pages: Path, name: str) -> Document:
    saved = Document.model_validate(json.loads((pages / f"{name}.json").read_text()))
    snapshot = pages / f"{name}.json.zst"
    if not snapshot.exists():
        return saved
    # A stored rendering is read again, so reader rules (product facts) apply too.
    read = from_snapshot(PageSnapshot.load(snapshot), ScrapeOptions())
    return read.model_copy(update={"url": saved.url, "fetched_at": saved.fetched_at})


def reply(case: Case, pages: Path) -> str:
    docs = tuple(_document(pages, name) for name in case.pages)
    if case.kind == "evidence":
        if case.search:
            # Search snippets participate in disagreement checks even without a page read.
            response = SearchResponse.model_validate_json((pages / case.search).read_bytes())
        else:
            results = tuple(SearchResult(url=d.url, title=d.title or d.url) for d in docs)
            response = SearchResponse(query=case.query, results=results)
        return render_evidence(response, docs, case.query, case.max_chars or 30_000)
    if case.kind == "batch":
        return render_batch(docs, case.max_chars or 30_000, case.query)
    return render_document(docs[0], case.max_chars, query=case.query)


def check(case: Case, text: str) -> list[str]:
    problems = [f"missing {needle!r}" for needle in case.needles if needle not in text]
    problems += [f"present {absent!r}" for absent in case.absent if absent in text]
    if len(text) > case.max_reply:
        problems.append(f"{len(text):,} characters > {case.max_reply:,}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pages", type=Path, default=PAGES)
    parser.add_argument(
        "--public-only", action="store_true", help="run only the repository's cases"
    )
    parser.add_argument("--only", default="", help="comma-separated case ids")
    parser.add_argument("--show", default="", help="print this case's reply")
    args = parser.parse_args()
    public = load_cases()
    private_file = args.pages / "cases.yaml"
    private = [] if args.public_only or not private_file.exists() else load_cases(private_file)
    print(f"Loaded {len(public)} public cases and {len(private)} private cases.")
    cases = public + private
    case_ids = {case.id for case in cases}
    if len(case_ids) != len(cases):
        parser.error("case IDs must be unique across the loaded files")
    wanted = set(filter(None, args.only.split(",")))
    if unknown := wanted - case_ids:
        parser.error(f"unknown case IDs in --only: {', '.join(sorted(unknown))}")
    failed = 0
    for case in cases:
        if wanted and case.id not in wanted:
            continue
        missing = [p for p in case.pages if not (args.pages / f"{p}.json").exists()]
        if case.search and not (args.pages / case.search).is_file():
            missing.append(case.search)
        if missing:
            print(f"MISSING {case.id}: no stored capture {', '.join(missing)} in {args.pages}")
            failed += 1
            continue
        text = reply(case, args.pages)
        if case.id == args.show:
            print(text)
        problems = check(case, text)
        failed += bool(problems)
        verdict = "ok  " if not problems else "FAIL"
        print(f"{verdict} {case.id:28s} {len(text):7,} chars  " + "; ".join(problems))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
