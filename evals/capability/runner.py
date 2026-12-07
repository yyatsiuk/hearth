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
from pathlib import Path

from evals.capability.analyze_data import ROWS, Cut, schedule
from evals.capability.commands import ARMS, PROMPT, Pins, command, server
from evals.capability.isolation import BENCH, CLAUDE, CODEX, external, policy_hash, session
from evals.capability.pin import output
from evals.capability.runtime import load_pins, measure
from evals.capability.tasks import Task, read_jsonl, read_tasks, write_jsonl

CONFIG = """[mcp]
tools = "core"
[fallback.firecrawl]
enabled = false
[connected_browser]
allow_mcp = false
[search]
min_interval_s = 21
searxng_url = "http://127.0.0.1:8081"
"""


def plan(
    tasks: list[Task], number: int, cut: Cut = "none", pilot: bool = False
) -> list[tuple[Task, str]]:
    if number not in (1, 2, 3) or (pilot and number != 1):
        raise ValueError("unknown pass")
    seen: Counter[str] = Counter()
    a_count = 0
    picks = []
    for i, task in enumerate(tasks):
        a = task.row.startswith("A")
        a_count += int(a)
        seen[task.row] += 1
        if number > 1 and (not a or seen[task.row] > 25):
            continue
        arms = list(ARMS) if number == 1 else ["cc_builtin", "cc_hearth"]
        if pilot:
            arms.append("cx_cached")
        arms = [
            arm
            for arm in arms
            if not (arm.startswith("cx") and cut != "none" and a and a_count > 50)
        ]
        shift = (i + number - 1) % len(arms)
        for arm in arms[shift:] + arms[:shift]:
            picks.append((task, arm))
    return picks


def versions(runtime: Path) -> None:
    p = json.loads((runtime / "pin.json").read_bytes())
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
        for arm in ("cc_hearth", "cx_hearth"):
            h = batch / arm
            h.mkdir(mode=0o700)
            (h / "config.toml").write_text(CONFIG)
    for arm in ("cc_hearth", "cx_hearth"):
        h = batch / arm
        if external(h) != h or (h / "config.toml").read_text() != CONFIG:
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


def interrupted(batch: Path, records: list[dict[str, object]]) -> None:
    marker = batch / "in-flight.json"
    if not marker.is_file():
        return
    prior = json.loads(marker.read_bytes())
    if records and all(records[-1].get(k) == v for k, v in prior.items()):
        marker.unlink()
        return
    raise ValueError(
        "an interrupted Hearth arm may have warmed this pass's cache; "
        "retain the invalid batch and start a fresh pass in a new folder"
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
    if not args.dry_run:
        reserve(batch, meta, args.resume)
    records = read_jsonl(batch / "runs.jsonl") if args.resume else []
    if args.resume:
        interrupted(batch, records)
    if [(r["id"], r["arm"]) for r in records] != [(t.id, a) for t, a in picks[: len(records)]]:
        raise ValueError("checkpoint differs from scheduled prefix")
    remaining = picks[len(records) :]
    if args.task_limit:
        ids = list(dict.fromkeys(task.id for task, _ in remaining))[: args.task_limit]
        remaining = [pair for pair in remaining if pair[0].id in ids]
    for task, name in remaining:
        arm = "cx_builtin" if name == "cx_cached" else name
        pin = replace(pins, mode="cached" if name == "cx_cached" else "live") if pilot else pins
        prompt = PROMPT + "\n\n" + task.question
        home = batch / arm
        if args.dry_run:
            preview(name, arm, runtime, home, pin, prompt)
            continue
        pace = BENCH / ".capability-last-end"
        if pace.exists():
            time.sleep(max(0, 21 - (time.time() - float(pace.read_text()))))
        marker = batch / "in-flight.json"
        if "hearth" in arm:
            with marker.open("x") as active:
                json.dump({"id": task.id, "arm": name}, active)
        started = datetime.now(UTC).isoformat()
        try:
            data = measure(
                arm, runtime, home, pin, prompt, batch / "transcripts" / f"{task.id}-{name}.jsonl"
            )
        finally:
            pace.write_text(str(time.time()))
            if "hearth" in arm:
                stop_own(runtime, home)
        records.append(
            {
                **data,
                "id": task.id,
                "row": task.row,
                "arm": name,
                "pass": args.pass_number,
                "started_at": started,
                "finished_at": datetime.now(UTC).isoformat(),
            }
        )
        write_jsonl(batch / "runs.jsonl", records)
        marker.unlink(missing_ok=True)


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
