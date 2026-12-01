"""Answer and grade the frozen public questions with one toolset per arm."""

import argparse
import fcntl
import json
import shutil
import sys
import time
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.neutral.analyze import arm_table
from evals.neutral.arms import ARM_HELP, DEFAULT_ARMS, Runtime, add_runtime_options, configs
from evals.neutral.model import FAILED, Answer, answer, grade_batch
from evals.neutral.outcomes import to_csv
from evals.neutral.sample import (
    FROZEN_SHA256,
    Question,
    default_directory,
    external,
    load_questions,
    load_sample,
    write_private,
)


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Every arm needs an authenticated Claude Code CLI.\n"
        + "\n".join(f"  {a:16} {what}" for a, what in ARM_HELP.items()),
    )
    directory = default_directory()
    parser.add_argument(
        "--questions",
        type=Path,
        default=directory / "questions.jsonl" if directory else None,
        help="rebuilt JSONL (default $HEARTH_EVALS_DIR/neutral/questions.jsonl)",
    )
    parser.add_argument(
        "--arms",
        nargs="+",
        choices=ARM_HELP,
        default=list(DEFAULT_ARMS),
        help="arm order before rotation (default: the six protocol arms)",
    )
    parser.add_argument("--core", action="store_true", help="only the frozen core of 50")
    parser.add_argument(
        "--limit-arm",
        action="append",
        default=[],
        metavar="ARM=N",
        help="only attempt the first N questions for this arm; core goes first",
    )
    parser.add_argument(
        "--stop-after-failures",
        default=3,
        type=int,
        help="drop an arm after N consecutive failed model calls (default 3)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="check counts and local prerequisites without starting a model or server",
    )
    parser.add_argument(
        "--grade-only", action="store_true", help="resume grading the private checkpoint"
    )
    parser.add_argument(
        "--out", type=Path, help="external outcome CSV; private checkpoint alongside it"
    )
    parser.add_argument(
        "--agent-home", type=Path, help="isolated reader home (default: agent-home beside CSV)"
    )
    add_runtime_options(parser)
    return parser


def limits_for(specs: list[str], arms: list[str]) -> dict[str, int]:
    limits = {}
    for spec in specs:
        arm, sep, count = spec.partition("=")
        if arm not in arms or not sep or not count.isdecimal():
            raise ValueError(f"--limit-arm expects a selected arm and a nonnegative count: {spec}")
        limits[arm] = int(count)
    return limits


def dry_run(args: argparse.Namespace, runtime: Runtime, limits: dict[str, int]) -> None:
    sample = [r for r in load_sample() if not args.core or r.core]
    counts = Counter(r.dataset for r in sample)
    print(f"{len(sample)} questions ({sum(s.core for s in sample)} core): {dict(counts)}")
    if args.questions and args.questions.is_file():
        load_questions(args.questions)
        print("questions.jsonl: present, frozen digest verified")
    else:
        print("questions.jsonl: missing; run fetch_questions.py before answering")
    for arm in args.arms:
        checks = ", ".join(
            f"{name}: {'present' if ok else 'missing'}"
            for name, ok in runtime.requirements(arm).items()
        )
        print(
            f"{arm} ({min(len(sample), limits.get(arm, len(sample)))}): {ARM_HELP[arm]}. {checks}"
        )
    if any(a.startswith("hearth") for a in args.arms):
        docker = "present" if shutil.which("docker") else "missing"
        print(f"Local Docker: {docker}. SearXNG: {runtime.search_url} (not contacted)")
    print("Local prerequisites only. Authentication, service health and credits are unchecked.")


def save(path: Path, runtime: Runtime, rows: list[Answer]) -> None:
    data = {
        "sample_sha256": FROZEN_SHA256,
        "runtime": runtime.settings_id(),
        "rows": [asdict(r) for r in rows],
    }
    write_private(path, json.dumps(data, ensure_ascii=False).encode())


def resume(path: Path, runtime: Runtime) -> list[Answer]:
    if not path.exists():
        return []
    data = json.loads(path.read_bytes())
    if data["runtime"] != runtime.settings_id() or data["sample_sha256"] != FROZEN_SHA256:
        raise ValueError("checkpoint runtime settings or sample differ; choose a new --out")
    rows = [Answer(**r) for r in data["rows"]]
    if len({(r.id, r.arm) for r in rows}) != len(rows):
        raise ValueError("duplicate question and arm in checkpoint")
    return [r for r in rows if r.answer != FAILED]


def answer_round(
    args: argparse.Namespace,
    runtime: Runtime,
    items: list[Question],
    rows: list[Answer],
    checkpoint: Path,
    limits: dict[str, int],
) -> list[Answer]:
    done = {(r.id, r.arm) for r in rows}
    failures: Counter[str] = Counter()
    arms = args.arms
    with configs(runtime, arms, args.agent_home or checkpoint.parent / "agent-home") as paths:
        for i, item in enumerate(items):
            shift = i % len(arms)
            for arm in arms[shift:] + arms[:shift]:
                if (
                    (item["id"], arm) in done
                    or i >= limits.get(arm, len(items))
                    or failures[arm] >= args.stop_after_failures
                ):
                    continue
                row = answer(runtime, arm, paths[arm], item)
                failures[arm] = failures[arm] + 1 if row.answer == FAILED else 0
                rows.append(row)
                save(checkpoint, runtime, rows)
                print(f"{item['id']} {arm} {row.seconds:.1f}s {row.tool_calls} calls", flush=True)
                if failures[arm] >= args.stop_after_failures:
                    print(
                        f"{arm} dropped after {failures[arm]} consecutive failed calls", flush=True
                    )
                time.sleep(4 if arm.startswith("hearth") else 1)
    return rows


def execute(args: argparse.Namespace, runtime: Runtime, limits: dict[str, int]) -> None:
    if args.questions is None or args.out is None or args.out.suffix != ".csv":
        raise ValueError("a run needs rebuilt --questions and an external --out ending in .csv")
    path = external(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    with external(path.with_suffix(".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another benchmark process is using this --out") from exc
        run_locked(args, runtime, limits, path)


def run_locked(
    args: argparse.Namespace, runtime: Runtime, limits: dict[str, int], path: Path
) -> None:
    checkpoint = external(path.with_suffix(".checkpoint.json"))
    if (path.exists() or args.grade_only) and not checkpoint.exists():
        raise ValueError("missing private checkpoint; use a new --out for a new run")
    items = sorted(load_questions(args.questions), key=lambda q: not q["core"])
    questions = {q["id"]: q for q in items}
    rows = resume(checkpoint, runtime)
    if args.core:
        items = [q for q in items if q["core"]]
    if not args.grade_only:
        missing = {k for a in args.arms for k, ok in runtime.requirements(a).items() if not ok}
        if missing:
            raise ValueError("missing prerequisites: " + ", ".join(sorted(missing)))
        rows = answer_round(args, runtime, items, rows, checkpoint, limits)
    elif not shutil.which(runtime.claude):
        raise ValueError(f"missing Claude Code executable: {runtime.claude}")
    todo = [i for i, r in enumerate(rows) if r.needs_grade]
    for start in range(0, len(todo), 12):
        indices = todo[start : start + 12]
        grades = grade_batch(runtime, [rows[i] for i in indices], questions)
        for case, i in enumerate(indices, 1):
            rows[i] = replace(rows[i], grade=grades.get(case, FAILED))
        save(checkpoint, runtime, rows)
    outcomes = [r.outcome(questions[r.id]["set"]) for r in rows]
    save(checkpoint, runtime, rows)
    write_private(path, to_csv(outcomes))
    print(arm_table(outcomes))
    print(f"Answering model: ${sum(r.cost for r in rows):.2f}; excludes grading and tool credits.")
    print(
        f"Failed answers: {sum(r.answer == FAILED for r in rows)}; "
        f"failed grades: {sum(r.grade == FAILED for r in rows)}"
    )


def main() -> None:
    parser = arguments()
    args = parser.parse_args()
    if len(args.arms) != len(set(args.arms)) or args.stop_after_failures < 1:
        parser.error("use distinct arms and a positive failure limit")
    try:
        limits = limits_for(args.limit_arm, args.arms)
        runtime = Runtime.from_args(args)
        if args.dry_run:
            dry_run(args, runtime, limits)
        else:
            execute(args, runtime, limits)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
