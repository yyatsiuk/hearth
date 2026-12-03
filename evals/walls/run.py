"""Run interleaved, fresh wall experiments against an external cases file."""

import argparse
import asyncio
import fcntl
import math
import random
import re
import signal
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from evals.walls.data import (
    Row,
    append_result,
    case_hashes,
    load,
    prepare_manifest,
    private_file,
    select_cases,
)
from evals.walls.reader import command_argv, hearth_command, read, read_async

from hearth.policy.gate import PolicyGate
from hearth.text.urls import normalize_url

__all__ = ["hearth_command", "read", "select_cases"]

DEFAULT_ATTEMPT_CONCURRENCY = 2


def readers_from(args: argparse.Namespace) -> dict[str, str]:
    readers = {}
    for item in args.reader:
        name, separator, command = item.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError("--reader requires a safe NAME=COMMAND")
        if name in readers:
            raise ValueError("Duplicate reader name")
        command_argv(command, "https://example.org/")
        readers[name] = command
    if args.hearth:
        if "hearth" in readers:
            raise ValueError("Use either --hearth or --reader hearth=COMMAND")
        readers["hearth"] = hearth_command(args.hearth)
    if not readers:
        raise ValueError("Give --hearth PATH or at least one --reader NAME=COMMAND")
    return readers


def reader_order(readers: dict[str, str], seed: int, case_id: str) -> list[str]:
    names = sorted(readers)
    random.Random(f"{seed}:{case_id}").shuffle(names)  # noqa: S311 - experimental randomization
    return names


def _provenance(case: Row) -> Row:
    return {
        key: case[key] for key in ("id", "host", "group", "source", "protection") if key in case
    }


async def admitted_cases(cases: list[Row], gate: PolicyGate) -> tuple[list[Row], list[str]]:
    allowed, excluded = [], []
    for case in cases:
        url = normalize_url(case["url"])
        host = case["host"].lower().rstrip(".")
        # Source case labels remove exactly one leading www.; keep that label for
        # splitting, sampling and pacing, but admit the actual URL through policy.
        if urlsplit(url).hostname not in {host, f"www.{host}"}:
            raise ValueError("Case host differs from URL host; repair source cases before running")
        admission = await gate.allows(url)
        if admission.allowed and admission.retry_on_block:
            allowed.append(case)
        else:
            excluded.append(case["id"])
    return allowed, excluded


def _manifest(args: argparse.Namespace, readers: dict[str, str], cases: list[Row]) -> Row:
    config_keys = (
        "split",
        "groups",
        "public_only",
        "challenges_only",
        "max_per_host",
        "gap",
        "hosts",
        "exclude_host",
        "timeout",
        "seed",
    )
    config = {key: getattr(args, key) for key in config_keys}
    # Older v2 manifests can resume under the new default cap. Explicit overrides
    # change the experiment configuration and require a separate result directory.
    if args.attempt_concurrency != DEFAULT_ATTEMPT_CONCURRENCY:
        config["attempt_concurrency"] = args.attempt_concurrency
    return {
        "version": 2,
        "started_at": datetime.now(UTC).isoformat(),
        "configuration": {"cases": str(args.cases.resolve()), **config},
        "attempt_concurrency": args.attempt_concurrency,
        "readers": readers,
        "selected_case_ids": [case["id"] for case in cases],
        "case_hashes": case_hashes(cases),
        "provenance": [_provenance(case) for case in cases],
    }


def _completed(out: Path, readers: dict[str, str], cases: list[Row]) -> dict[str, dict[str, Row]]:
    selected = {case["id"]: case for case in cases}
    hashes = case_hashes(cases)
    completed = {}
    for name in readers:
        path = out / f"results.{name}.jsonl"
        # Opens securely and also creates empty 0600 files for zero-case runs.
        with private_file(path, append=True):
            pass
        rows = load(path)
        if set(rows) - selected.keys() or any(
            not isinstance(row.get("status"), str) for row in rows.values()
        ):
            raise ValueError("Result ids or statuses do not match this experiment")
        completed[name] = _recover_attempts(out, name, selected, hashes, rows)
    return completed


def _recover_attempts(
    out: Path, name: str, cases: dict[str, Row], hashes: dict[str, str], rows: dict[str, Row]
) -> dict[str, Row]:
    journal = out / f"attempts.{name}.jsonl"
    with private_file(journal, append=True):
        pass
    intents = load(journal)
    if set(intents) - cases.keys() or any(
        row.get("case_hash") != hashes[case_id] or row.get("reader") != name
        for case_id, row in intents.items()
    ):
        raise ValueError("Attempt journal does not match this experiment")
    if any(row.get("case_hash") != hashes[case_id] for case_id, row in rows.items()):
        raise ValueError("Result case content fingerprint does not match this experiment")
    recovered = dict(rows)
    for case_id, intent in intents.items():
        if case_id not in rows:
            row = {
                **_provenance(cases[case_id]),
                **intent,
                "status": "no_answer",
                "markdown": "",
                "reason": "interrupted_attempt",
                "recorded_at": datetime.now(UTC).isoformat(),
            }
            append_result(out / f"results.{name}.jsonl", row)
            recovered[case_id] = row
    return recovered


def _rate_limited(row: Row) -> bool:
    return (
        row.get("http_status") == 429
        or bool(row.get("retry_after"))
        or row.get("kind") in ("http_429", "rate_limited")
    )


class Experiment:
    def __init__(
        self, args: argparse.Namespace, readers: dict[str, str], gate: PolicyGate, cases: list[Row]
    ) -> None:
        self.args, self.readers, self.gate = args, readers, gate
        self.resuming = (args.out_dir / "manifest.json").exists()
        prepare_manifest(args.out_dir, _manifest(args, readers, cases))
        self.hashes = case_hashes(cases)
        self.done = _completed(args.out_dir, readers, cases)
        self.host_capacity = asyncio.Semaphore(args.hosts)
        self.attempt_capacity = asyncio.Semaphore(args.attempt_concurrency)

    async def host(self, cases: list[Row]) -> None:
        # Older v2 results may retain only the block kind. Check all readers before
        # dispatch, since a missing result can precede the reader that saw the limit.
        if any(
            _rate_limited(rows[case["id"]])
            for case in cases
            for rows in self.done.values()
            if case["id"] in rows
        ):
            return
        async with self.host_capacity:
            # A fresh gap at resume also covers an interrupted read lacking a result row.
            ready = time.monotonic() + (self.args.gap if self.resuming else 0)
            for case in cases:
                for name in reader_order(self.readers, self.args.seed, case["id"]):
                    if case["id"] in self.done[name]:
                        continue
                    await asyncio.sleep(max(0, ready - time.monotonic()))
                    row, sent = await self.attempt(case, name)
                    append_result(
                        self.args.out_dir / f"results.{name}.jsonl",
                        {
                            **_provenance(case),
                            **row,
                            "reader": name,
                            "case_hash": self.hashes[case["id"]],
                            "finished_at": datetime.now(UTC).isoformat(),
                        },
                    )
                    if _rate_limited(row):
                        return
                    if sent:
                        ready = time.monotonic() + self.args.gap

    async def attempt(self, case: Row, name: str) -> tuple[Row, bool]:
        # Reloading admission and policy pacing happen after the harness gap, not only
        # during selection. Nothing rewrites HOME, HEARTH_HOME, or the machine policy.
        # Host pacing waits outside the attempt cap. Recheck policy after queueing
        # for that cap, then timestamp dispatch so a long queue cannot compress starts.
        async with self.gate.network_slot(case["url"]) as lease, self.attempt_capacity:
            current = await self.gate.allows(case["url"])
            if not all(a.allowed and a.retry_on_block for a in (lease.admission, current)):
                return {"status": "policy_excluded", "markdown": "", "ms": 0}, False
            # This durable intent precedes dispatch. An interrupted or crashed attempt
            # is unknown, never permission to fetch the same case/reader again.
            append_result(
                self.args.out_dir / f"attempts.{name}.jsonl",
                {
                    "id": case["id"],
                    "reader": name,
                    "case_hash": self.hashes[case["id"]],
                    "started_at": datetime.now(UTC).isoformat(),
                },
            )
            await lease.acknowledge()
            return await read_async(self.readers[name], case["url"], self.args.timeout), True


async def run_experiment(args: argparse.Namespace, gate: PolicyGate | None = None) -> None:
    readers = readers_from(args)
    cases = select_cases(
        args.cases,
        split=args.split,
        max_per_host=args.max_per_host,
        exclude_hosts=args.exclude_host,
        groups=args.groups,
        public_only=args.public_only,
        challenges_only=args.challenges_only,
        seed=args.seed,
    )
    gate = gate if gate is not None else PolicyGate()
    cases, excluded = await admitted_cases(cases, gate)
    args.out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with private_file(args.out_dir / ".run.lock", append=True) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another runner owns this --out-dir") from exc
        experiment = Experiment(args, readers, gate, cases)
        queues: dict[str, list[Row]] = defaultdict(list)
        for case in cases:
            queues[case["host"].lower().rstrip(".")].append(case)
        print(
            f"Selected {len(cases)} pages on {len(queues)} hosts; "
            f"{len(excluded)} policy exclusions; "
            f"{len(readers)} readers. Results: {args.out_dir}",
            flush=True,
        )
        async with asyncio.TaskGroup() as tasks:
            for queue in queues.values():
                tasks.create_task(experiment.host(queue))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--reader", action="append", default=[], metavar="NAME=COMMAND")
    ap.add_argument("--hearth", help="fresh local Hearth baseline executable")
    ap.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    ap.add_argument("--groups", default="wall,control,refusal")
    ap.add_argument("--public-only", action="store_true")
    ap.add_argument("--challenges-only", action="store_true")
    ap.add_argument("--max-per-host", type=int, choices=range(1, 6), default=5)
    ap.add_argument(
        "--gap", type=float, default=3.0, help="minimum seconds after each completed read"
    )
    ap.add_argument("--hosts", type=int, default=3)
    ap.add_argument(
        "--attempt-concurrency",
        type=int,
        default=DEFAULT_ATTEMPT_CONCURRENCY,
        help="maximum simultaneous reader calls across all host queues (default 2)",
    )
    ap.add_argument("--exclude-host", action="append", default=[])
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--seed", type=int, default=1)
    return ap


async def _interruptible(args: argparse.Namespace) -> None:
    loop, task = asyncio.get_running_loop(), asyncio.current_task()
    assert task is not None
    previous = signal.getsignal(signal.SIGTERM)
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await run_experiment(args)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, previous)


def main() -> None:
    ap = parser()
    args = ap.parse_args()
    if args.hosts < 1 or not math.isfinite(args.gap) or args.gap < 0:
        ap.error("hosts must be positive and gap finite and nonnegative")
    if args.attempt_concurrency < 1:
        ap.error("attempt-concurrency must be positive")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        ap.error("timeout must be finite and positive")
    try:
        asyncio.run(_interruptible(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise SystemExit(130) from None
    except (ValueError, OSError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
