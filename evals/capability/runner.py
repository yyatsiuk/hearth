"""Rotate the five arms on frozen tasks, then repeat the two Claude arms on the A core."""

import argparse
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from evals.capability import checkpoint, invalid
from evals.capability.analyze_data import ROWS, Cut, schedule
from evals.capability.client_lifetime import await_client_exit
from evals.capability.commands import ARMS, PROMPT, Pins, command, server
from evals.capability.container_lease import recover_services
from evals.capability.containers import (
    SEARXNG_URL,
    pass_services,
    verify_search_pin,
)
from evals.capability.isolation import BENCH, CLAUDE, CODEX, external, policy_hash, session
from evals.capability.pin import output
from evals.capability.runtime import load_pins, measure
from evals.capability.tasks import Record, Task, read_jsonl, read_tasks, write_jsonl

CONFIG = f"""[mcp]
tools = "core"
[fallback.firecrawl]
enabled = false
[connected_browser]
allow_mcp = false
[search]
min_interval_s = 21
searxng_url = "{SEARXNG_URL}"
"""


def plan(
    tasks: list[Task], number: int, cut: Cut = "none", pilot: bool = False
) -> list[tuple[Task, str]]:
    if number not in (1, 2, 3) or (pilot and number != 1):
        raise ValueError("unknown pass")
    seen: Counter[str] = Counter()
    orders: Counter[tuple[str, ...]] = Counter()
    picks = []
    for task in tasks:
        a = task.row.startswith("A")
        seen[task.row] += 1
        if number > 1 and (not a or seen[task.row] > 25):
            continue
        arms = list(ARMS) if number == 1 else ["cc_builtin", "cc_hearth"]
        if pilot:
            arms.append("cx_cached")
        arms = [
            arm
            for arm in arms
            if not (arm.startswith("cx") and cut != "none" and a and seen[task.row] > 25)
        ]
        # Rotate the starting position every two tasks. Reverse the entire second order
        # so each pair, including the shell comparison, gets an equal share of first reads.
        key = tuple(arms)
        index = orders[key]
        orders[key] += 1
        shift = (index // 2 + number - 1) % len(arms)
        ordered = arms[shift:] + arms[:shift]
        if (index + number - 1) % 2:
            ordered.reverse()
        for arm in ordered:
            picks.append((task, arm))
    return picks


def versions(runtime: Path) -> None:
    p = json.loads((runtime / "pin.json").read_bytes())
    verify_search_pin(runtime / "source", p)
    if p["policy_sha256"] != policy_hash():
        raise ValueError("machine policy changed since pin")
    for key, args in (
        ("claude_version", [str(CLAUDE), "--version"]),
        ("codex_version", [str(CODEX), "--version"]),
        ("commit", ["git", "-C", str(runtime / "source"), "rev-parse", "HEAD"]),
        ("image", ["docker", "image", "inspect", p["image"], "--format", "{{.Id}}"]),
    ):
        if output(args) != p[key]:
            raise ValueError(f"pin changed: {key}")


def reserve(batch: Path, settings: dict[str, object], resume: bool) -> None:
    record = batch / "schedule.json"
    if resume:
        if json.loads(record.read_bytes()) != settings:
            raise ValueError("resume requires identical tasks, settings, pass and pins")
    else:
        batch.mkdir(mode=0o700, parents=True, exist_ok=False)
        record.write_text(json.dumps(settings, indent=2) + "\n")
        (batch / "runs.jsonl").touch(exist_ok=False)
        (batch / "invalid-runs.jsonl").touch(exist_ok=False)
        for arm in ("cc_hearth", "cx_hearth"):
            h = batch / arm
            h.mkdir(mode=0o700)
            (h / "config.toml").write_text(CONFIG)
    for arm in ("cc_hearth", "cx_hearth"):
        h = batch / arm
        saved = batch / ".before-attempt" / "config.toml"
        config = h / "config.toml"
        marker = batch / "in-flight.json"
        # A process can stop between removing and replacing the interrupted arm's home.
        if resume and marker.exists() and json.loads(marker.read_bytes()).get("arm") == arm:
            config = saved
        if external(h) != h or config.read_text() != CONFIG:
            raise ValueError("benchmark home moved or configuration changed")


def stop_own(runtime: Path, home: Path) -> None:
    conf = server(runtime, external(home))
    with session("docker") as s:
        env = conf["env"]
        assert isinstance(env, dict)
        subprocess.run(  # noqa: S603
            [str(conf["command"]), "daemon", "stop"],
            env={**s.env, **env},
            cwd=s.cwd,
            capture_output=True,
            check=True,
            timeout=30,
        )


def check_tasks(tasks: list[Task], pilot: bool, cut: Cut) -> None:
    if pilot:
        counts = Counter(t.row for t in tasks)
        if set(counts) != set(ROWS) or len(tasks) != 12 or counts["A1"] != 2:
            raise ValueError("pilot requires the separate twelve-task pilot draw")
    else:
        schedule(tasks, cut, False)


def preview(name: str, arm: str, runtime: Path, home: Path, pin: Pins, prompt: str) -> None:
    argv = command(arm, runtime, home, pin, prompt)
    with session("docker") as scratch:
        if arm == "cc_shell":
            argv[2:2] = ["--cidfile", str(scratch.root / "cid")]
        print(f"{name} (cwd {scratch.cwd})\n{shlex.join(argv)}")


def run(args: argparse.Namespace) -> None:
    runtime, batch = external(args.runtime), external(args.batch)
    pins = load_pins(runtime)
    tasks = list(read_tasks(args.tasks).values())
    pilot = args.pilot
    if not args.dry_run:
        check_tasks(tasks, pilot, args.cut)
        versions(runtime)
    if args.mode:
        pins = replace(pins, mode=args.mode)
    picks = plan(tasks[:1] if args.dry_run else tasks, args.pass_number, args.cut, pilot)
    meta = {
        "tasks_sha256": hashlib.sha256(args.tasks.read_bytes()).hexdigest(),
        "pass": args.pass_number,
        "cut": args.cut,
        "pilot": pilot,
        "mode": pins.mode,
        "pin": json.loads((runtime / "pin.json").read_bytes()),
    }
    if args.dry_run:
        for task, name in picks:
            arm = "cx_builtin" if name == "cx_cached" else name
            pin = replace(pins, mode="cached" if name == "cx_cached" else "live") if pilot else pins
            preview(name, arm, runtime, batch / arm, pin, PROMPT + "\n\n" + task.question)
        return
    reserve(batch, meta, args.resume)
    await_client_exit(batch)
    recover_services(batch)
    records = read_jsonl(batch / "runs.jsonl")
    checkpoint.recover(batch, records, partial(stop_own, runtime))
    keys = [(t.id, a) for t, a in picks]
    done = {(r["id"], r["arm"]) for r in records}
    if len(done) != len(records) or not done.issubset(keys):
        raise ValueError("checkpoint differs from scheduled task-arm pairs")
    remaining = [(t, a) for t, a in picks if (t.id, a) not in done]
    if args.task_limit:
        ids = list(dict.fromkeys(task.id for task, _ in remaining))[: args.task_limit]
        remaining = [pair for pair in remaining if pair[0].id in ids]
    if not remaining:
        return
    with pass_services(runtime, meta["pin"], batch) as network:
        run_pairs(
            remaining,
            runtime,
            batch,
            replace(pins, network=network),
            args.pass_number,
            pilot,
            records,
        )


def pause_between_runs() -> None:
    pace = BENCH / ".capability-last-end"
    if pace.exists():
        time.sleep(max(0, 21 - (time.time() - float(pace.read_text()))))


def run_pairs(
    picks: list[tuple[Task, str]],
    runtime: Path,
    batch: Path,
    pins: Pins,
    number: int,
    pilot: bool,
    records: list[Record],
) -> None:
    streak = 0
    deferred = 0
    for task, name in picks:
        arm = "cx_builtin" if name == "cx_cached" else name
        pin = replace(pins, mode="cached" if name == "cx_cached" else "live") if pilot else pins
        home = batch / arm
        for attempt in (1, 2):
            pause_between_runs()
            item = checkpoint.begin(batch, task.id, name)
            started = datetime.now(UTC).isoformat()
            try:
                data = measure(
                    arm,
                    runtime,
                    home,
                    pin,
                    PROMPT + "\n\n" + task.question,
                    batch / "transcripts" / f"{task.id}-{name}.jsonl",
                )
                if arm in {"cc_hearth", "cx_hearth"}:
                    stop_own(runtime, home)
            except (
                ValueError,
                RuntimeError,
                OSError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
                ExceptionGroup,
            ) as exc:
                # Only deliberately sanitized diagnostics are safe outside private transcripts.
                phase, reason = (
                    (exc.step, exc.reason)
                    if isinstance(exc, invalid.InvalidRun)
                    else ("per-run check", f"failed run check ({type(exc).__name__})")
                )
                invalid.record(
                    batch,
                    task.id,
                    name,
                    phase,
                    reason,
                    attempt=attempt,
                    attempt_id=item["attempt_id"],
                    **{"pass": number},
                )
                checkpoint.recover(batch, records, partial(stop_own, runtime))
                streak += 1
                if streak >= 3:
                    raise invalid.StopPass(
                        "three consecutive invalid runs; resume after recovery"
                    ) from None
                if attempt == 2:
                    deferred += 1
                continue
            finally:
                (BENCH / ".capability-last-end").write_text(str(time.time()))
            entry = {
                **data,
                "id": task.id,
                "row": task.row,
                "arm": name,
                "pass": number,
                "started_at": started,
                "finished_at": datetime.now(UTC).isoformat(),
            }
            write_jsonl(batch / "runs.jsonl", [*records, entry])
            records.append(entry)
            checkpoint.clear(batch)
            streak = 0
            break
    if deferred:
        raise invalid.StopPass(
            f"{deferred} task-arm pairs still invalid after a retry; resume after recovery"
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--batch", type=Path, required=True)
    p.add_argument("--tasks", type=Path, required=True)
    p.add_argument("--pass", type=int, default=1, dest="pass_number", choices=(1, 2, 3))
    p.add_argument("--mode", choices=("live", "cached"))
    p.add_argument("--cut", choices=("none", "codex-50", "a-80"), default="none")
    p.add_argument("--pilot", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--task-limit", type=int, help="complete this many task blocks this night, then checkpoint"
    )
    args = p.parse_args()
    if args.task_limit is not None and args.task_limit < 1:
        p.error("--task-limit must be positive")
    os.umask(0o077)
    if args.dry_run:
        run(args)
        return
    BENCH.mkdir(mode=0o700, exist_ok=True)
    with (BENCH / ".capability.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args)


if __name__ == "__main__":
    main()
