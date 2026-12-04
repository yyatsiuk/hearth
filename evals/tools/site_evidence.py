"""Site-restricted evidence benchmark: does `evidence --site` reach and read the page of a
documentation site that answers a question?

    HEARTH_HOME=<fresh> uv run python evals/tools/site_evidence.py run <out-dir>
        [--replay <earlier out-dir>] [--cooldown 25] [--only id,id]
    uv run python evals/tools/site_evidence.py table <out-dir>

`run` asks each question of evals/site/questions.jsonl the way `hearth evidence
"<question>" --site <host>` does (one search restricted to the site, the first five
distinct results read in one daemon call with one deadline, the reply rendered at 4,000
characters) through the daemon of
this checkout, one question at a time, with searches at least 3.2 s apart. It stores each
search response, so `--replay` can read and render again from the same engine results
without searching. `--cooldown` waits before each question so that reads a previous reply
gave up on have finished. `table` prints the counts per site and overall.

A question names one gold page. A result is that page when its URL is the same after
normalising (no query, fragment, trailing slash, index.html or `.md` source suffix;
docs.pydantic.dev/<rest> is pydantic.dev/docs/validation/<rest>, its 301 target), or the
same page under another documentation version when the question names no version.
"In the reply" uses the answers eval's test: every word of the gold answer within a
window of the answer's length plus four words.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hearth.answers.evidence.client import enough, read_results
from hearth.answers.evidence.compose import render
from hearth.daemon.client import ServiceClient
from hearth.models import Document, SearchOptions, SearchResponse
from hearth.search.health import degraded
from hearth.tools.requests import SearchRequest

# Any: a question is one parsed line of questions.jsonl (id, site, class, question, url, answer).
type Question = dict[str, Any]
QUESTIONS = Path(__file__).resolve().parents[1] / "site" / "questions.jsonl"
MAX_CHARS, PAGES, WAIT_S, SEARCH_GAP_S = 4000, 5, 6.0, 3.2
VERSIONED = {
    "docs.djangoproject.com": re.compile(r"^(/en/)[^/]+(/.*)$"),
    "pydantic.dev": re.compile(r"^(/docs/validation/)[^/]+(/.*)$"),
    "prometheus.io": re.compile(r"^(/docs/prometheus/)[^/]+(/.*)$"),
}
WORD = re.compile(r"[^\W_]+")
STOP = {"the", "a", "an", "of", "and", "in", "on", "at", "to", "st", "nd", "rd", "th"}
SCAFFOLD = re.compile(r"\[\d{1,2}\]|^\s*\d{1,2}\.\s", re.M)


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"(?<=\d)[,  ](?=\d{3}\b)", "", text)
    return WORD.findall(text)


def present(context: str, answer: str) -> bool:
    context = SCAFFOLD.sub(" ", context)
    wanted = [t for t in tokens(answer) if t not in STOP] or tokens(answer)
    have, need = tokens(context), Counter(wanted)
    window = len(wanted) + 4
    for start in (i for i, t in enumerate(have) if t in need):
        seen = Counter(t for t in have[start : start + window] if t in need)
        if all(seen[t] >= n for t, n in need.items()):
            return True
    return False


def normal(url: str) -> tuple[str, str]:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    path = re.sub(r"/index\.html?$", "/", parts.path or "/")
    path = re.sub(r"\.md$", "", path).rstrip("/") or "/"
    if host == "docs.pydantic.dev":
        host, path = "pydantic.dev", "/docs/validation" + (path if path != "/" else "")
    return host, path


def any_version(host: str, path: str) -> tuple[str, str]:
    pattern = VERSIONED.get(host)
    if pattern and (m := pattern.match(path + "/")):
        return host, (m.group(1) + "*" + m.group(2)).rstrip("/")
    return host, path


def is_gold(question: Question, url: str) -> bool:
    gold, other = normal(question["url"]), normal(url)
    if gold == other:
        return True
    return not question["names_version"] and any_version(*gold) == any_version(*other)


async def ask(
    client: ServiceClient, question: Question, stored: SearchResponse | None, last: list[float]
) -> tuple[SearchResponse, tuple[Document, ...], str, dict[str, float]]:
    request = SearchRequest(
        cwd=str(Path.cwd()),
        source="cli",
        query=question["question"],
        options=SearchOptions(site=question["site"]),
    )
    start = time.monotonic()
    if stored is None:
        await asyncio.sleep(max(0.0, last[0] + SEARCH_GAP_S - time.monotonic()))
        last[0] = time.monotonic()
        stored = await client.search(request)
        if degraded(stored):
            print("degraded search: waiting five minutes", flush=True)
            await asyncio.sleep(300)
    searched = time.monotonic()
    # As `evidence` reads (a site-restricted search waits for `pages` readings).
    shown, documents = await read_results(
        client, request, stored, pages=PAGES, wait_s=WAIT_S, enough=enough(request)
    )
    # As `evidence` renders it: a spare can read a result below the fifth.
    reply = render(shown, documents, question["question"], MAX_CHARS, page_limit=len(documents))
    end = time.monotonic()
    return stored, documents, reply, {"search_s": searched - start, "total_s": end - start}


def row(
    question: Question, response: SearchResponse, documents: tuple[Document, ...], reply: str
) -> dict[str, object]:
    urls = [r.url for r in response.results]
    read_ok = [d for d in documents if d.status == "ok"]
    return {
        "id": question["id"],
        "site": question["site"],
        "class": question["class"],
        "results": len(urls),
        "result_urls": urls,
        "docs": [
            {
                "url": d.url,
                "final_url": d.final_url,
                "status": d.status,
                "tier": d.tier,
                "source": d.meta.get("html_source", ""),
            }
            for d in documents
        ],
        "gold_rank": next((i + 1 for i, u in enumerate(urls) if is_gold(question, u)), None),
        "gold_read": any(
            is_gold(question, d.url) or is_gold(question, d.final_url) for d in read_ok
        ),
        "answer_in_reply": present(reply, question["answer"]),
        "answer_in_read_pages": any(present(d.markdown, question["answer"]) for d in read_ok),
        "degraded": degraded(response),
    }


async def run(args: argparse.Namespace) -> None:
    questions = [json.loads(line) for line in QUESTIONS.open()]
    if args.only:
        questions = [q for q in questions if q["id"] in set(args.only.split(","))]
    out: Path = args.out
    (out / "responses").mkdir(parents=True, exist_ok=True)
    (out / "replies").mkdir(exist_ok=True)
    last = [float("-inf")]
    async with ServiceClient() as client:
        for q in questions:
            await asyncio.sleep(args.cooldown)
            stored = None
            if args.replay:
                path = args.replay / "responses" / f"{q['id']}.json"
                stored = SearchResponse.model_validate_json(path.read_text())
            response, documents, reply, timing = await ask(client, q, stored, last)
            result = {**row(q, response, documents, reply), **timing}
            (out / "responses" / f"{q['id']}.json").write_text(response.model_dump_json())
            (out / "replies" / f"{q['id']}.txt").write_text(reply)
            with (out / "results.jsonl").open("a") as f:
                f.write(json.dumps(result) + "\n")
            print(
                f"{q['id']:15s} gold={result['gold_rank']} read={result['gold_read']} "
                f"reply={result['answer_in_reply']} {timing['total_s']:.1f}s",
                flush=True,
            )


def table(out: Path) -> None:
    rows = {r["id"]: r for r in map(json.loads, (out / "results.jsonl").open())}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows.values():
        groups[r["site"]].append(r)
        groups[f"{r['class']} (all sites)"].append(r)
        groups["overall"].append(r)
    print(
        "| group | n | gold in first 5 | gold in first 10 | gold read | answer in reply | "
        "answer in pages read | median s |"
    )
    print("|---|---|---|---|---|---|---|---|")
    # Sites first, then the deep and shallow halves, then everything.
    order = sorted(groups, key=lambda g: (g == "overall", g.endswith("(all sites)")))
    for name in order:
        members = groups[name]
        n = len(members)
        top5 = sum(1 for r in members if r["gold_rank"] and r["gold_rank"] <= 5)
        top10 = sum(1 for r in members if r["gold_rank"])
        cells = (
            top5,
            top10,
            sum(r["gold_read"] for r in members),
            sum(r["answer_in_reply"] for r in members),
            sum(r["answer_in_read_pages"] for r in members),
        )
        median = statistics.median(r["total_s"] for r in members)
        print(f"| {name} | {n} | " + " | ".join(f"{c}/{n}" for c in cells) + f" | {median:.1f} |")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    go = sub.add_parser("run")
    go.add_argument("out", type=Path)
    go.add_argument("--replay", type=Path)
    go.add_argument("--cooldown", type=float, default=0.0)
    go.add_argument("--only", default="")
    show = sub.add_parser("table")
    show.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        asyncio.run(run(args))
    else:
        table(args.out)


if __name__ == "__main__":
    main()
