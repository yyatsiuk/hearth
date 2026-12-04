"""Grade how useful each candidate page is for its query, with an LLM that reads the page.

    python -m evals.ranking.judge --max-index 30 [--model claude-opus-5-5] [--workers 4]

The judge sees the query, the URL and what hearth extracted from the page: its start and the
passages that share the most words with the query. It never sees the search snippet or any
system's ranking. Pages hearth could not read are not sent; they are recorded as unreadable.
Output: <home>/ranking/judgments/<query id>.json. Re-running grades only what is missing.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from evals.ranking.pool import (
    HOME,
    Pool,
    graded,
    index_of,
    is_copy,
    load_pool,
    page_path,
    settled,
    volume_failure,
)

BATCH = 10
HEAD_CHARS, WINDOW_CHARS, WINDOWS = 1500, 900, 3
MIN_WORDS = 25  # fewer words than this is a shell, not a page
STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "vs",
        "what",
        "when",
        "why",
        "with",
    ]
)

RUBRIC = """You grade web search results for a software engineer's research agent.

For each page you get the search query and what the agent's reader extracted from the page:
the start of the page and the passages that share the most words with the query. Work out
what the person who wrote the query needs. Queries are often keyword lists. Quoted phrases,
named authors, venues, sites, versions and years are requirements, not hints.

Grade how useful opening this page is for that need:
3 = exactly right. The specific document the query names (the paper itself, the official
    documentation page, the announcement, the original post), or a page that answers the
    need completely and specifically.
2 = clearly useful. Answers most of the need or holds key specifics, but is incomplete, or
    is a secondary source when the query names a primary one.
1 = on the topic but does not meet the need: background, a hub or listing page, a different
    version or product, or the query's terms appear without the information asked for.
0 = useless: off topic, the wrong entity, filler with no substance, or the extracted text
    is an error page, a consent or login wall, or navigation only.

Judge only what the extracted text shows. Do not reward a page for its reputation or its
title if the text shown does not deliver. Grade every page on its own, not against the others.

Reply with JSON only, no prose and no code fence:
{"grades": [{"id": <number>, "grade": <0-3>, "why": "<at most 12 words>"}]}"""


def excerpt(markdown: str, query: str) -> str:
    head, rest = markdown[:HEAD_CHARS], markdown[HEAD_CHARS:]
    terms = {t for t in re.findall(r"\w+", query.lower()) if t not in STOP and len(t) > 1}
    windows = [rest[i : i + WINDOW_CHARS] for i in range(0, len(rest), WINDOW_CHARS)]
    scored = []
    for index, window in enumerate(windows):
        words = set(re.findall(r"\w+", window.lower()))
        hits = len(terms & words)
        if hits:
            scored.append((hits, -index, index, window))
    best = sorted(sorted(scored, reverse=True)[:WINDOWS], key=lambda item: item[2])
    parts = [head] + [f"[...]\n{window}" for _, _, _, window in best]
    return "\n".join(parts).strip()


def model_command(environ: dict[str, str]) -> str:
    """The Claude Code to grade with.

    Inside the desktop app `claude` on PATH can be an older install that does not know the
    grading model (2026-11-17: 2.1.44 answered "does not support this model"); the app
    names its own in CLAUDE_CODE_EXECPATH. HEARTH_JUDGE_CLAUDE overrides both.
    """
    return environ.get("HEARTH_JUDGE_CLAUDE") or environ.get("CLAUDE_CODE_EXECPATH") or "claude"


def clean_env(environ: dict[str, str]) -> dict[str, str]:
    """The environment without a surrounding Claude Code session's variables.

    A grading call is an independent print-mode run. Started from inside a session it
    inherits the session's marker and is refused as a nested session.
    """
    return {name: value for name, value in environ.items() if not name.startswith("CLAUDE")}


# Any: each item is a grade object parsed from the model's JSON reply, read at the first use.
def ask(model: str, prompt: str) -> dict[int, dict[str, Any]]:
    done = subprocess.run(
        [
            model_command(dict(os.environ)),
            "-p",
            "--model",
            model,
            "--system-prompt",
            RUBRIC,
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--output-format",
            "json",
        ],
        input=prompt,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=clean_env(dict(os.environ)),
    )
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:
        said = " ".join((done.stderr or done.stdout).split())[:200]
        raise ValueError(
            f"the model command gave no JSON (exit {done.returncode}): {said}"
        ) from exc
    if answer.get("is_error"):
        raise ValueError(f"the model command failed: {str(answer.get('result'))[:200]}")
    text = str(answer["result"]).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    grades = json.loads(text)["grades"]
    return {int(item["id"]): item for item in grades if int(item["grade"]) in (0, 1, 2, 3)}


def unreadable_entry(page: dict[str, object]) -> dict[str, object] | None:
    """The judgment of a page hearth could not read, or None when it could.

    A dead page is graded like a useless one. A page that failed only because of this
    eval's volume is marked unknown, and scoring leaves it out.
    """
    words = page.get("words")
    copy = is_copy(page)  # the page itself was blocked or gone (pool.is_copy)
    if page.get("status") == "ok" and isinstance(words, int) and words >= MIN_WORDS and not copy:
        return None
    status = "copy of a blocked or gone page" if copy else page.get("status")
    entry: dict[str, object] = {"readable": False, "status": status, "grade": None}
    if volume_failure(page):
        entry["unknown"] = True
    return entry


def judge_query(pool: Pool, model: str) -> tuple[str, int, int]:
    path = HOME / "judgments" / f"{pool.id}.json"
    record: dict[str, dict[str, object]] = json.loads(path.read_text()) if path.exists() else {}
    todo: list[tuple[str, str]] = []
    for candidate in pool.candidates:
        if not graded(pool.id, candidate.url) or not page_path(candidate.url).exists():
            continue
        known = record.get(candidate.url)
        if known and known.get("readable"):
            continue
        # An unreadable entry is derived again each run: the page may have been read since.
        record.pop(candidate.url, None)
        page = json.loads(page_path(candidate.url).read_text())
        if not settled(page):
            continue  # a timeout or rate limit: wait for the page to be read again
        dead = unreadable_entry(page)
        if dead is not None:
            record[candidate.url] = dead
            continue
        title = page.get("title") or candidate.title
        todo.append(
            (
                candidate.url,
                f"URL: {candidate.url}\nTitle: {title}\n{excerpt(page['markdown'], pool.query)}",
            )
        )
    random.Random(pool.id).shuffle(todo)
    failed = 0
    for start in range(0, len(todo), BATCH):
        batch = todo[start : start + BATCH]
        pages = "\n\n".join(f"=== PAGE {i} ===\n{text}" for i, (_, text) in enumerate(batch, 1))
        try:
            grades = ask(model, f"QUERY: {pool.query}\n\n{pages}")
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            # Said, not only counted: a whole collection once went ungraded for 25 minutes
            # behind a quiet failure count.
            print(
                f"{pool.id}: grading failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            failed += len(batch)
            continue
        for i, (url, _) in enumerate(batch, 1):
            if i in grades:
                record[url] = {
                    "readable": True,
                    "grade": int(grades[i]["grade"]),
                    "why": str(grades[i].get("why", ""))[:120],
                    "model": model,
                }
            else:
                failed += 1
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    return pool.id, len(record), failed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-index", type=int, default=30)
    parser.add_argument("--min-index", type=int, default=0)
    parser.add_argument("--model", default="claude-opus-5-5")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--only", nargs="*", default=[])
    args = parser.parse_args()
    (HOME / "judgments").mkdir(parents=True, exist_ok=True)
    pools = [
        # The widest pool: grading a page no order uses yet costs little and lets every
        # variant be scored against the same judged set.
        load_pool(path, plain_fallback=True)
        for path in sorted((HOME / "candidates").glob("*.json"))
        if args.min_index <= index_of(path.stem) <= args.max_index
        and (not args.only or path.stem in args.only)
    ]
    total_failed = 0
    with ThreadPoolExecutor(args.workers) as executor:
        for query_id, judged, failed in executor.map(lambda p: judge_query(p, args.model), pools):
            total_failed += failed
            print(f"{query_id}: {judged} recorded, {failed} failed", flush=True)
    print(f"grading pass finished: {len(pools)} queries, {total_failed} results failed", flush=True)
    return 1 if total_failed else 0


if __name__ == "__main__":
    sys.exit(main())
