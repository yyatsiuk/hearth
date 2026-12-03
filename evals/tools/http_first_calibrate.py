"""Calibrate and measure the HTTP-first read path on the eval's HTML cases.

    capture  For each HTML case, read the page live in the browser, then ask it once over
             plain HTTP with the client the HTTP-first path uses. Stores the browser
             Document and the raw response under --out. Serial, two seconds between cases.
    score    Re-extract every stored response without a browser and compare it with the
             browser reading: agreement both ways, needle recall and anti-needles, times.
    trust    Read each case with [http_first] enabled, N times in a row, waiting for the
             background comparison after each read; reports which reads were served over
             HTTP and how long each took.

Run with HEARTH_HOME pointing at a scratch directory so the live cache and host records
are not touched. Live requests go only to URLs in evals/cases (AGENTS.md rule 4).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import time
from pathlib import Path

from hearth.config import HTTPFirstSettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.agreement import agreement
from hearth.engine.http_first.checks import document_verdict, plain_verdict
from hearth.engine.http_first.client import plain_client
from hearth.engine.http_first.extract import read_plain
from hearth.evalkit.cases import Case, load_cases
from hearth.evalkit.score import score
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope

BROWSER = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
SKIP_CATEGORIES = {"pdf", "text"}


def html_cases(captures: Path | None) -> list[Case]:
    """Cases the browser tier reads: not files, not adapters (by the stored capture kind)."""
    cases = [c for c in load_cases() if c.category not in SKIP_CATEGORIES]
    if captures is None:
        return cases
    kept = []
    for case in cases:
        manifest = captures / "snapshots" / f"{case.id}.capture.json"
        kind = json.loads(manifest.read_text())["kind"] if manifest.exists() else "snapshot"
        if kind in {"snapshot", "document"} and not case.id.startswith(("error-dns", "error-tls")):
            kept.append(case)
    return kept


async def capture(out: Path, captures: Path | None, only: set[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    async with Engine(passes=None) as engine:
        client = plain_client(PolicyGate(engine.settings))
        try:
            for case in html_cases(captures):
                if only and case.id not in only:
                    continue
                start = time.monotonic()
                with request_scope("eval"):
                    document = await engine.scrape(case.url, BROWSER)
                browser_s = time.monotonic() - start
                await asyncio.sleep(1)
                start = time.monotonic()
                failure = None
                try:
                    raw = await client.fetch(case.url, timeout=10)
                    raw.save(out / "raw" / case.id)
                except Exception as exc:  # recorded, not raised: a refusal is a result
                    failure = f"{type(exc).__name__}: {str(exc)[:200]}"
                http_s = time.monotonic() - start
                (out / f"{case.id}.browser.json").write_text(document.model_dump_json())
                (out / f"{case.id}.timing.json").write_text(
                    json.dumps({"browser_s": browser_s, "http_s": http_s, "failure": failure})
                )
                print(
                    f"{case.id}: browser {document.status} {browser_s:.2f}s, http {http_s:.2f}s"
                    f"{' ' + failure if failure else ''}",
                    flush=True,
                )
                await asyncio.sleep(2)
        finally:
            await client.close()


def _plain(raw: RawResource) -> tuple[Document | None, str, float]:
    start = time.monotonic()
    verdict = plain_verdict(raw)
    if verdict is not None:
        return None, verdict, time.monotonic() - start
    try:
        document = read_plain(raw, ScrapeOptions())
    except ValueError as exc:
        return None, f"extract: {exc}", time.monotonic() - start
    return document, document_verdict(document) or "", time.monotonic() - start


def score_all(out: Path, captures: Path | None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for case in html_cases(captures):
        path = out / f"{case.id}.browser.json"
        if not path.exists():
            continue
        browser = Document.model_validate_json(path.read_text())
        timing = json.loads((out / f"{case.id}.timing.json").read_text())
        row: dict[str, object] = {
            "id": case.id,
            "category": case.category,
            "browser_status": browser.status,
            "browser_s": round(timing["browser_s"], 2),
            "http_s": round(timing["http_s"], 2),
        }
        browser_score = score(case, browser.markdown, status=browser.status)
        row["browser_recall"] = round(browser_score.recall, 3)
        row["browser_noise"] = round(browser_score.noise, 3)
        prefix = out / "raw" / case.id
        if timing["failure"] or not prefix.with_suffix(".json").exists():
            row["plain"] = f"fetch: {timing['failure']}"
            rows.append(row)
            continue
        raw = RawResource.load(prefix)
        row["http_status"] = raw.status
        row["bytes"] = len(raw.body)
        document, why, extract_s = _plain(raw)
        row["extract_ms"] = round(extract_s * 1000)
        if document is None:
            row["plain"] = why
            rows.append(row)
            continue
        row["served"] = not why
        plain_score = score(case, document.markdown, status=document.status)
        found = agreement(browser.markdown, document.markdown)
        row.update(
            plain=why or document.status,
            plain_words=document.stats.words,
            browser_words=browser.stats.words,
            plain_warnings=",".join(document.diagnostics.warnings),
            recall=round(found.recall, 3),
            precision=round(found.precision, 3),
            agreement=round(found.score, 3),
            plain_needles=round(plain_score.recall, 3),
            plain_noise=round(plain_score.noise, 3),
            missing=list(plain_score.missing_needles),
            noisy=list(plain_score.present_anti_needles),
        )
        rows.append(row)
    return rows


async def trust(out: Path, captures: Path | None, rounds: int, only: set[str]) -> None:
    # Every comparison, spot check and demotion, with its reason, for the report.
    handler = logging.FileHandler(out / "trust.log")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    controller_log = logging.getLogger("hearth.engine.http_first")
    controller_log.setLevel(logging.INFO)
    controller_log.addHandler(handler)
    settings = Settings(http_first=HTTPFirstSettings(enabled=True))
    results = []
    async with Engine(settings, passes=None) as engine:
        for case in html_cases(captures):
            if only and case.id not in only:
                continue
            for attempt in range(1, rounds + 1):
                start = time.monotonic()
                document = await engine.scrape(case.url, ScrapeOptions(fresh=True, fallback=False))
                seconds = time.monotonic() - start
                await engine.http_first.drain()
                record = await engine.http_first.store.get(case.url)
                served = document.meta.get("html_source") == "http_first"
                results.append(
                    {
                        "id": case.id,
                        "round": attempt,
                        "served_http": served,
                        "status": document.status,
                        "seconds": round(seconds, 2),
                        "words": document.stats.words,
                        "trusted_after": record.trusted,
                        "streak_after": record.streak,
                    }
                )
                (out / "trust").mkdir(parents=True, exist_ok=True)
                (out / "trust" / f"{case.id}.{attempt}.json").write_text(document.model_dump_json())
                print(json.dumps(results[-1]), flush=True)
                await asyncio.sleep(2)
    (out / "trust.json").write_text(json.dumps(results, indent=1))


def summary(rows: list[dict[str, object]]) -> None:
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    scored = [r for r in rows if "agreement" in r]
    if scored:
        values = sorted(float(r["agreement"]) for r in scored)  # type: ignore[arg-type]
        print(
            f"scored {len(scored)} of {len(rows)}; agreement median {statistics.median(values):.3f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["capture", "score", "trust"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--captures", type=Path, help="eval capture root, to pick HTML cases")
    parser.add_argument("--only", default="", help="comma-separated case ids")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument(
        "--from-score", action="store_true", help="only cases the browser read ok in score.json"
    )
    args = parser.parse_args()
    only = {item for item in args.only.split(",") if item}
    if args.from_score:
        rows = json.loads((args.out / "score.json").read_text())
        only |= {row["id"] for row in rows if row["browser_status"] == "ok"}
    if args.command == "capture":
        asyncio.run(capture(args.out, args.captures, only))
    elif args.command == "score":
        rows = score_all(args.out, args.captures)
        (args.out / "score.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
        summary(rows)
    else:
        asyncio.run(trust(args.out, args.captures, args.rounds, only))


if __name__ == "__main__":
    main()
