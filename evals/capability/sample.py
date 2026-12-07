"""Draw frozen task slots. Reject and refill without changing the stratum or seed."""

import argparse
import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from evals.capability.authors import prepare as write_task
from evals.capability.capture_manual import UNAVAILABLE
from evals.capability.draw_pauses import KEPT_FAILING, DownloadPauses
from evals.capability.network import DownloadFailed, PoolError, Reject
from evals.capability.overlap import key
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.neutral.sample import external, write_private

type Data = dict[str, Any]
type Prepare = Callable[[str, int, str, Data, random.Random], Data]
type Plan = Mapping[str, tuple[str, ...]]
FULL = {
    "A1": ("docs",) * 50,
    "A2": ("shared",) * 50,
    "B1": ("js",) * 10,
    "B2": ("arxiv", "nist", "osti", "scotus", "rfc-pdf") * 2,
    "B3": ("csv", "xlsx") * 5,
    "B4": ("rfc", "w3c", "man7") * 3 + ("rfc",),
    "B5": ("docs",) * 10,
    "B6": ("pypi", "github") * 5,
    "B7": ("video",) * 10,
    "C1": ("docs",) * 10,
    "C2": ("mixed",) * 10,
}
PILOT = {row: seq[: 2 if row == "A1" else 1] for row, seq in FULL.items()}


class Source(Protocol):
    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]: ...
    def check(self, url: str) -> None: ...
    def capture(self, row: str, n: int, c: Candidate, rng: random.Random) -> tuple[str, Data]: ...
    def kept(self, task: Data) -> None: ...


def _rng(seed: str, *parts: object) -> random.Random:
    digest = hashlib.sha256(json.dumps([seed, *parts]).encode()).digest()
    return random.Random(digest)  # noqa: S311 - reproducible public draws


def _prepare(
    source: Source, prepare: Prepare, seed: str, event: Data, url: str, evidence: Data
) -> Data:
    row, n, attempt = event["row"], event["ordinal"], event["attempt"]
    try:
        return prepare(row, n, url, evidence, _rng(seed, row, n, attempt, "author"))
    except Reject as exc:
        if not (
            str(exc) == "no checkable fact" and row in {"A1", "A2"} and evidence.get("_suppressed")
        ):
            raise
        review = getattr(source, "review_questionless", None)
        if review is None:
            raise PoolError("missing ordinary-browser review facility") from exc
        manual = review(url, _rng(seed, row, n, attempt, "manual"))
        return prepare(row, n, url, manual, _rng(seed, row, n, attempt, "author"))


def draw(  # noqa: PLR0912, PLR0915
    seed: str,
    plan: Plan,
    source: Source,
    prepare: Prepare,
    log: Callable[[Data], None],
    *,
    restored: list[Data] | None = None,
    pauses: DownloadPauses | None = None,
) -> list[Data]:
    """A journal can resume an interrupted draw with previously checked tasks and rejections.

    `pauses` records each pause for a candidate's own failed download and rejects a candidate
    whose download keeps failing (draw_pauses.py); without it every such failure pauses.
    """
    streams: dict[tuple[str, str], Iterator[Candidate]] = {}
    history = iter(restored or [])
    seen: set[bytes] = set()
    hosts: set[str | None] = set()
    result = []
    for row, families in plan.items():
        for n, primary in enumerate(families, 1):
            fallback = [f for f in ("rfc", "w3c", "man7") if f != primary] if row == "B4" else []
            queue = iter([primary, *fallback])
            family = next(queue)
            for attempt in range(1, 1_000_001):
                if (row, family) not in streams:
                    streams[row, family] = source.stream(family, _rng(seed, row, family, "pool"))
                candidate = next(streams[row, family], None)
                if candidate is None:
                    replacement = next(queue, None)
                    if replacement is None:
                        raise PoolError(f"{row} {primary} exhausted before task {n}")
                    family = replacement
                    continue
                event: Data = {"row": row, "ordinal": n, "attempt": attempt, "pool": family}
                prior = next(history, None)
                if prior is not None:
                    if any(prior[k] != value for k, value in event.items()):
                        raise ValueError("draw journal disagrees with the replayed pool")
                    task = prior.get("task")
                    if task is None:
                        continue
                else:
                    try:
                        if row == "B1":
                            event["frame"] = (
                                "Tranco" if candidate.kind == "tranco" else "package/shared"
                            )
                        source.check(candidate.url)
                        event["source_url"] = candidate.url
                        try:
                            url, evidence = source.capture(
                                row, n, candidate, _rng(seed, row, n, attempt, "capture")
                            )
                        except DownloadFailed as failure:
                            if pauses is None or not pauses.exhausted(event, str(failure)):
                                raise
                            raise Reject(KEPT_FAILING) from failure
                        for field in ("plain_status", "github_homepage_fallback"):
                            if field in evidence:
                                event[field] = evidence[field]
                        source.check(url)
                        event["url"] = url
                        if key(url) in seen:
                            raise Reject("duplicate draw")
                        if row == "C2" and urlsplit(url).hostname in hosts:
                            raise Reject("duplicate control host")
                        event["qualified"] = True
                        task = _prepare(source, prepare, seed, event, url, evidence)
                        source.kept(task)
                    except Reject as cause:
                        if cause.plain_status is not None:
                            event["plain_status"] = cause.plain_status
                        if str(cause) in {
                            "machine policy",
                            "overlap",
                            "ineligible address",
                            "nonpublic address",
                        }:
                            event.pop("source_url", None)
                            event.pop("url", None)
                        log(event | {"decision": "rejected", "reason": str(cause)})
                        continue
                    log(
                        event
                        | {"decision": "kept", "reason": "verified and screened", "task": task}
                    )
                seen.add(key(task["url"]))
                if row == "C2":
                    hosts.add(urlsplit(task["url"]).hostname)
                result.append(task)
                break
            else:
                raise PoolError("draw attempt limit exceeded")
    if next(history, None) is not None:
        raise ValueError("draw journal has extra records")
    return result


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", required=True, help="pilot or the last 16 lowercase block hash digits")
    p.add_argument(
        "--as-of", required=True, help="ISO 8601 block time or pilot draw time with UTC offset"
    )
    p.add_argument("--private", type=Path, required=True, help="private replay and capture folder")
    p.add_argument("--out", type=Path, required=True, help="task and draw log directory")
    p.add_argument(
        "--runtime", type=Path, required=True, help="clean no-tool author runtime config"
    )
    p.add_argument("--private-evals", type=Path)
    p.add_argument(
        "--no-manual",
        action="store_true",
        help="log and reject candidates that need a new manual observation",
    )
    p.add_argument("--block-a-80", action="store_true", help="predeclared size cut before scoring")
    args = p.parse_args()
    if args.seed != "pilot" and not re.fullmatch("[0-9a-f]{16}", args.seed):
        p.error("invalid seed")
    # A block hash begins with zeroes at current difficulty; its last digits carry the entropy.
    if args.seed == "0" * 16:
        p.error("an all-zero seed is the start of a block hash; use its last 16 digits")
    instant = datetime.fromisoformat(args.as_of)
    if instant.tzinfo is None:
        p.error("as-of needs a UTC offset")
    if args.seed == "pilot" and args.block_a_80:
        p.error("pilot size is fixed")
    private = external(args.private)
    if (private / "trial.json").exists():
        p.error("use a separate private directory for the task draw")
    plan = (
        PILOT
        if args.seed == "pilot"
        else {k: v[:40] if args.block_a_80 and k.startswith("A") else v for k, v in FULL.items()}
    )

    source = LiveSource.open(
        private, instant, private_evals=args.private_evals, no_manual=args.no_manual
    )
    meta = {"seed": args.seed, "time": instant.isoformat(), "plan": plan}
    manifest = private / "draw.json"
    content = json.dumps(meta, sort_keys=True).encode()
    if manifest.exists() and manifest.read_bytes() != content:
        raise ValueError("use a separate private directory for each draw")
    write_private(manifest, content)
    journal = private / "draw-journal.jsonl"
    prior = (
        [json.loads(line) for line in journal.read_bytes().splitlines()] if journal.exists() else []
    )

    def record(event: Data) -> None:
        prior.append(event)
        write_private(journal, b"".join(json.dumps(e).encode() + b"\n" for e in prior))

    tasks = draw(
        args.seed,
        plan,
        source,
        partial(write_task, runtime=args.runtime, headings=source.headings),
        record,
        restored=prior.copy(),
        pauses=DownloadPauses(private / "draw-pauses.jsonl"),
    )
    args.out.mkdir(parents=True, exist_ok=True)
    entries = [{k: v for k, v in e.items() if k != "task"} for e in prior]
    for fname, records in (("tasks.jsonl", tasks), ("draw.jsonl", entries)):
        path = args.out / fname
        payload = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in records)
        if path.exists() and path.read_text() != payload:
            raise ValueError("existing public output differs; choose a new output directory")
        path.write_text(payload)
    unavailable = Counter(
        e["row"]
        for e in entries
        if e["decision"] == "rejected" and e["reason"].startswith(UNAVAILABLE)
    )
    summary: Data = {
        "kept": len(tasks),
        "a1_github_homepage_fallback_kept": sum(
            1
            for e in entries
            if e["row"] == "A1" and e["decision"] == "kept" and e.get("github_homepage_fallback")
        ),
        "rejections": dict(Counter(e["reason"] for e in entries if e["decision"] == "rejected")),
    }
    if args.no_manual or unavailable:
        summary["manual_unavailable_by_row"] = {row: unavailable[row] for row in plan}
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
