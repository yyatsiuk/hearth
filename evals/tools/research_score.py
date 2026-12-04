"""Score only text the caller received, and locate missing evidence in the corresponding trace."""

from __future__ import annotations

import argparse
import gzip
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import parse_qs, urlsplit

from hearth.search.parsing import plain_words
from hearth.text.urls import normalize_url


@dataclass(frozen=True)
class Source:
    url: str
    text: str
    dated: bool
    page: bool
    final_url: str = ""
    passage: str = ""


# One scored fact: rank, answer flags, the listing and engine ranks, and the cause. The
# values are booleans, numbers, strings, lists and dicts, written out as JSON.
type Detail = dict[str, object]


class Scored(TypedDict):
    id: str
    kind: str
    panel: str
    tool: str
    facts: list[Detail]
    all_sources: bool
    complete: bool
    all_dated: bool
    characters: int
    seconds: float


def same_page(url: str, urls: Iterable[str]) -> bool:
    def key(value: str) -> tuple[str, str, str]:
        parts = urlsplit(normalize_url(value))
        return parts.netloc.removeprefix("www."), parts.path.rstrip("/"), parts.query

    if not url:
        return False
    try:
        actual = key(url)
    except (ValueError, UnicodeError):
        return False
    return any(actual == key(other) for other in urls)


def matches(fact: dict[str, Any], text: str) -> bool:
    # Link destinations, PDF page numbers and the selector's omission counters are scaffolding.
    text = re.sub(r"\]\(https?://[^\s)]*\)", "]", text)
    text = re.sub(r"<!-- page \d+(?: \(OCR\))? -->|\[… [\d,]+ words skipped …\]", "", text)
    plain = " ".join(text.split())
    for hit in re.finditer(fact["pattern"], plain, re.I):
        start, end = hit.span()
        if start and plain[start - 1].isalnum() and plain[start].isalnum():
            continue
        if end < len(plain) and plain[end - 1].isalnum() and plain[end].isalnum():
            continue
        return True
    return False


def body(text: str, label: str) -> str:
    match = re.search(
        rf"^--- {label} \(untrusted; token=([0-9a-f]+)\) ---\n(.*?)\n--- end of {label} \(token=\1\) ---$",
        text,
        re.S | re.M,
    )
    return match[2] if match else ""


def sources(record: dict[str, Any]) -> list[Source]:
    tool, wire, reply = record["tool"], record["wire"], record["reply"]
    if record["error"]:
        return []
    if tool == "search":
        rankings = []
        for item in wire["/v1/search"]["results"]:
            text = item["snippet"]
            split = re.search(r"(?:^|\n)Page passage: ", text)
            page_ok = (item.get("page") or {}).get("status") == "ok"
            passage = text[split.end() :] if split and page_ok else ""
            rankings.append(
                Source(item["url"], text, bool(item["published"]), False, passage=passage)
            )
        return rankings
    if tool == "scrape":
        d = wire["/v1/scrape"]
        head = reply.split("\nPassages for ", 1)[0]
        dated = bool(re.search(r"^(Published|Updated): \d{4}-", head, re.M))
        return [
            Source(
                d["url"], body(reply, "page content"), dated, d["status"] == "ok", d["final_url"]
            )
        ]
    answer = wire["/v1/evidence"]
    titles = {r["url"]: r["title"] for r in answer["search"]["results"]}
    docs = {p["url"]: p["document"] for p in answer["pages"] if p["document"]}
    sections = re.split(
        r"^\[(\d+)\] ([^\n]*)\n(https?://[^\n]+)\n?", body(reply, "evidence"), flags=re.M
    )
    result = []
    for _, header, url, text in zip(
        sections[1::4], sections[2::4], sections[3::4], sections[4::4], strict=True
    ):
        if url not in titles:
            continue
        doc = docs.get(url) or {}
        # A date in a title is not a source date. The renderer separates attribution by middle dots.
        title = " ".join((titles[url] or doc.get("title") or "Untitled").split())
        title = title[:159] + "…" if len(title) > 160 else title
        suffix = header.removeprefix(title).rsplit(" · ", 1)[0]
        dated = bool(re.search(r" · (?:updated |listing )?\d{4}-\d\d-\d\d", suffix))
        snippet = text.startswith("Snippet: ")
        result.append(
            Source(
                url,
                text,
                dated,
                bool(doc.get("status") == "ok" and not snippet),
                doc.get("final_url", ""),
            )
        )
    return result


def engine_lists(folder: Path | None) -> dict[str, dict[str, list[str]]]:
    inventory: dict[str, dict[str, list[str]]] = defaultdict(dict)
    if folder:
        for file in folder.glob("*.json"):
            record = json.loads(file.read_text())
            params = parse_qs(urlsplit(record["path"]).query)
            if "q" not in params:
                continue
            engine = params["engines"][0]
            inventory[params["q"][0]][engine] = [
                row["url"]
                for row in record["data"].get("results", [])
                if not row.get("engines") or engine in row["engines"]
            ]
    return inventory


def diagnose(
    fact: dict[str, Any],
    doc: dict[str, Any],
    displayed: bool,
) -> str:
    if doc["status"] != "ok":
        reason = (
            (doc.get("block") or {}).get("kind")
            or doc.get("http_status")
            or doc.get("error")
            or "unspecified"
        )
        return f"read {doc['status']} ({reason})"
    if matches(fact, doc["markdown"]):
        return "passage omitted answer" if displayed else "source omitted from reply"
    meta = doc.get("meta", {})
    if "page" in fact and int(meta.get("pdf_last_page", fact["page"])) < fact["page"]:
        return "PDF window ended before gold page"
    return (
        "answer absent from returned document"
        if displayed
        else "source omitted; read lacked answer"
    )


def detail(
    fact: dict[str, Any],
    record: dict[str, Any],
    shown: list[Source],
    engines: dict[str, list[list[str]]] | None,
) -> Detail:
    accepted = fact["urls"]
    matching = [
        (i, s)
        for i, s in enumerate(shown, 1)
        if same_page(s.url, accepted) or same_page(s.final_url, accepted)
    ]
    hits = [(i, s) for i, s in matching if matches(fact, s.text)]
    summary: Detail = {
        "rank": next((i for i, _ in matching), None),
        "answer": bool(hits),
        "answer_anywhere": any(matches(fact, s.text) for s in shown),
        "dated": any(s.dated for _, s in matching),
        "page_answer": any(s.page or matches(fact, s.passage) for _, s in hits),
    }
    if record["tool"] == "search":
        # Remove only the labelled passage from the very same returned text. This holds
        # the engine responses, page reads, ranks and query wording fixed.
        summary["listing_answer"] = any(
            matches(fact, s.text.removesuffix(s.passage).removesuffix("Page passage: "))
            if s.passage
            else matches(fact, s.text)
            for _, s in matching
        )
    if record["error"]:
        return dict(**summary, cause="tool error")
    tool, wire = record["tool"], record["wire"]
    selection = wire.get("/v1/evidence", {})
    search = selection.get("search", wire.get("/v1/search", {}))
    rows = search.get("results", [])
    ranked = [i for i, r in enumerate(rows, 1) if same_page(r["url"], accepted)]
    if tool == "search" and ranked:
        # A missing page note can be a deadline or an unattempted read. Only record a
        # specific failure when the daemon actually returned its status.
        summary["deep_pages"] = [
            rows[i - 1].get("page") or {"status": "unreported"} for i in ranked
        ]
    engine_ranks = {}
    for name, lists in (engines or {}).items():
        # Keep an actual engine position even when multiple row queries went to the engine.
        ranks = [i for urls in lists for i, url in enumerate(urls, 1) if same_page(url, accepted)]
        if ranks:
            engine_ranks[name] = min(ranks)
    summary.update(listing_rank=min(ranked, default=None), engine_ranks=engine_ranks)
    if hits:
        return dict(**summary, cause=None)
    if tool == "scrape":
        return dict(**summary, cause=diagnose(fact, wire["/v1/scrape"], True))
    docs = [
        p["document"]
        for p in selection.get("pages", [])
        if p["document"]
        and (same_page(p["url"], accepted) or same_page(p["document"]["final_url"], accepted))
    ]
    if docs:
        doc = next(
            (d for d in docs if d["status"] == "ok" and matches(fact, d["markdown"])), docs[0]
        )
        cause = diagnose(fact, doc, bool(matching))
    elif ranked:
        cause = (
            "deep listing lacked answer" if tool == "search" else "listed outside completed reads"
        )
    elif not engines:
        cause = "absent from returned listings (no engine trace)"
    elif not engine_ranks:
        cause = "absent from captured engine lists"
    elif not any(e["ok"] and e["name"] in engine_ranks for e in search["engines"]):
        cause = "only in late or failed engine list"
    else:
        cause = "engine returned source below listing cutoff"
    return dict(**summary, cause=cause)


def score(
    case: dict[str, Any],
    record: dict[str, Any],
    inventory: dict[str, dict[str, list[str]]] | None,
) -> Scored:
    shown = sources(record)
    question = case["question"]
    engines: dict[str, list[list[str]]] | None = None
    if inventory is not None:
        queries = record.get("engine_queries") or [question, plain_words(question)]
        engines = defaultdict(list)
        for query in queries:
            for engine, urls in inventory.get(query, {}).items():
                if (
                    query != question
                    and query == plain_words(question)
                    and engine != "duckduckgo web"
                ):
                    continue
                engines[engine].append(urls)
    facts = [detail(f, record, shown, engines) for f in case["facts"]]
    return {
        "id": case["id"],
        "kind": case["kind"],
        "panel": case.get("panel", "original"),
        "tool": record["tool"],
        "facts": facts,
        "all_sources": all(f["rank"] for f in facts),
        "complete": all(f["answer"] for f in facts),
        "all_dated": all(f["dated"] for f in facts),
        "characters": record["characters"],
        "seconds": record["seconds"],
    }


def main() -> None:
    from research_cases import fingerprint, tasks  # noqa: PLC0415 - script entry point

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("evals/research/cases.yaml"))
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument(
        "--engines", type=Path, help="Individual SearXNG replies from the research recorder"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inventory = engine_lists(args.engines) if args.engines else None
    counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    with args.out.open("w") as out:
        for case in tasks(args.cases):
            for tool in ("evidence", "search", *(("scrape",) if case.get("url") else ())):
                path = args.captures / f"{case['id']}.{tool}.json.gz"
                with gzip.open(path, "rt") as file:
                    record = json.load(file)
                    if record["task_hash"] != fingerprint(case):
                        raise ValueError(f"Task changed since capture: {path}")
                    row = score(case, record, inventory)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                counts[case["kind"], tool].update(
                    tasks=1,
                    sources=row["all_sources"],
                    answers=row["complete"],
                    dates=row["all_dated"],
                )
    for (kind, tool), count in counts.items():
        print(f"{kind:16} {tool:8} {dict(count)}")


if __name__ == "__main__":
    main()
