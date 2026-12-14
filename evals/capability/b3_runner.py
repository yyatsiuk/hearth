"""Run one benchmark 3 task through its arms. Dry-run prints argv and masks secrets."""

import argparse
import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from evals.capability import b3_canary, containers
from evals.capability.b3_codex import require_effort
from evals.capability.b3_finish import TranscriptPaths
from evals.capability.b3_locks import attempt_slot
from evals.capability.b3_manifest import EXTRA_PASSES, PASSES, expected, run_error
from evals.capability.b3_plan import BenchTask, arms_for, number_tasks
from evals.capability.b3_rivals import unconfigured
from evals.capability.b3_services import BRIDGE, Service, arm_services
from evals.capability.commands import B3_ARMS, PROMPT, Pins, command
from evals.capability.container_lease import docker
from evals.capability.invalid import InvalidRun, StopPass, record, require_classified
from evals.capability.isolation import CODEX
from evals.capability.mcp_bridge import serve
from evals.capability.runner import exhausted, stop_own
from evals.capability.runtime import load_pins, measure
from evals.capability.tasks import read_jsonl, write_jsonl

Measure = Callable[..., dict[str, object]]


def mask(argv: list[str], *secrets: str) -> list[str]:
    hidden = [secret for secret in secrets if len(secret) >= 8]
    masked: list[str] = []
    for arg in argv:
        text = arg
        for secret in hidden:
            text = text.replace(secret, "***")
        masked.append(text)
    return masked


def _pins_for(arm: str, pins: Pins) -> Pins:
    current = pins
    if arm in BRIDGE and not current.mcp_url:
        current = replace(current, mcp_url="http://capbench-mcp:9/mcp")
    if arm == "cc_crawl4ai" and not current.mcp_config:
        current = replace(
            current,
            mcp_config="/run/secrets/crawl4ai-mcp.json",
            mcp_env=current.mcp_env or "/capbench-crawl4ai.env",
        )
    if arm == "cc_tavily" and not current.mcp_config:
        current = replace(
            current, mcp_config="/capbench-tavily-mcp.json", mcp_env="/capbench-tavily.key"
        )
    return current


def dry_run(
    task: BenchTask,
    runtime: Path,
    home: Path,
    pins: Pins,
    arms: tuple[str, ...] = B3_ARMS,
    number: int = 1,
) -> str:
    """Every arm's argv for this task. Secrets longer than 8 characters are masked."""
    prompt = PROMPT + "\n\n" + task.question
    scheduled = " ".join(arm for arm in arms_for(task, number) if arm in arms)
    lines = [f"scheduled {scheduled}"]
    scratch = Path("/capbench-scratch")
    for arm in arms:
        argv = command(arm, runtime, home, _pins_for(arm, pins), prompt, scratch)
        lines.append(arm)
        lines.append(shlex.join(mask(argv, pins.mcp_token)))
    return "\n".join(lines) + "\n"


def _save(batch: Path, task: BenchTask, arm: str, number: int, data: dict[str, object]) -> None:
    path = batch / "runs.jsonl"
    prior = read_jsonl(path) if path.exists() else []
    row = {
        **data,
        "id": task.id,
        "row": task.row,
        "arm": arm,
        "pass": number,
        "finished_at": datetime.now(UTC).isoformat(),
    }
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_jsonl(path, [*prior, row])


def _requeue(batch: Path) -> int:
    path = batch / "runs.jsonl"
    quarantine = batch / "runs.quarantined.jsonl"
    keep, rejected = [], []
    for row in read_jsonl(path):
        if reason := run_error(row):
            rejected.append(row | {"quarantine_reason": reason})
        else:
            keep.append(row)
    if rejected:
        # Persist every rejected row before replacing the scored file.
        prior = read_jsonl(quarantine) if quarantine.exists() else []
        write_jsonl(quarantine, [*prior, *rejected])
        write_jsonl(path, keep)
    return len(rejected)


@dataclass(frozen=True)
class Job:
    task: BenchTask
    runtime: Path
    home: Path
    pins: Pins
    batch: Path
    snapshot: Path
    number: int
    local_state: Path | None = None


def run_arm(
    job: Job,
    arm: str,
    *,
    run: Callable[..., str] = docker,
    measure_fn: Measure = measure,
    attempt: int = 1,
    stop: Callable[[Path], None] | None = None,
    bridge: object = serve,
) -> dict[str, object] | InvalidRun:
    """One attempt. An invalid run is journaled and returned for the retry rule."""
    prompt = PROMPT + "\n\n" + job.task.question
    suffix = "" if job.number == 1 else f"-pass{job.number}"
    folder = job.batch / "transcripts"
    paths = TranscriptPaths(
        folder / f"{job.task.id}-{arm}{suffix}.jsonl",
        folder / "invalid" / f"{job.task.id}-{arm}-pass{job.number}-a{attempt}.jsonl",
    )
    service = Service(
        arm,
        job.pins,
        job.runtime,
        job.home,
        job.batch / "work" / f"{job.task.id}-{arm}",
        job.snapshot,
        job.local_state,
    )
    try:
        if arm.startswith("cx_"):
            require_effort(job.pins, CODEX)
        with (
            attempt_slot(job.task, arm),
            arm_services(
                service,
                run=run,
                stop=stop or (lambda path: stop_own(job.runtime, path)),
                bridge=bridge,
            ) as ready,
        ):
            result = measure_fn(arm, job.runtime, job.home, ready.pins, prompt, paths, ready.shared)
            require_classified(result)
            return result
    except StopPass:
        raise
    except (
        ValueError,
        RuntimeError,
        OSError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        ExceptionGroup,
    ) as error:
        # Docker and client exceptions can contain credentials or prompt text.
        exc = (
            error
            if isinstance(error, InvalidRun)
            else InvalidRun("arm setup", f"arm failed ({type(error).__name__})")
        )
        evidence = {}
        if exc.cause == "unclassified" and paths.invalid and paths.invalid.is_file():
            evidence["transcript_path"] = str(paths.invalid)
        record(
            job.batch,
            job.task.id,
            arm,
            exc.step,
            exc.reason,
            cause=exc.cause,
            origin="runner",
            attempt=attempt,
            **{"pass": job.number},
            **evidence,
        )
        return exc


def _prior(batch: Path, task_id: str, arm: str, number: int) -> list[dict[str, object]]:
    path = batch / "invalid-runs.jsonl"
    if not path.is_file():
        return []
    return [
        row
        for row in read_jsonl(path)
        if row.get("origin", "runner") == "runner"
        and (row.get("task"), row.get("arm"), row.get("pass", 1)) == (task_id, arm, number)
    ]


def _vendors(arm: str) -> set[str]:
    # The Tavily arm waits on Claude and on the Tavily account.
    agent = arm.split("_", 1)[0]
    return {agent, "tavily"} if arm == "cc_tavily" else {agent}


def _unconfigured(arm: str, pins: Pins) -> str | None:
    image = {"cc_tavily": pins.tavily_image, "cc_pagesift": pins.pagesift_image}.get(arm, "")
    return unconfigured(arm, image)


def _blocked_by(arm: str, failure: InvalidRun) -> str:
    # A Tavily account limit pauses only the Tavily arm, not every Claude arm.
    if arm == "cc_tavily" and failure.reason.startswith("tavily "):
        return "tavily"
    return arm.split("_", 1)[0]


def _done(batch: Path, number: int, scheduled: set[tuple[str, str]]) -> set[tuple[str, str]]:
    path = batch / "runs.jsonl"
    done: set[tuple[str, str]] = set()
    if not path.is_file():
        return done
    for row in read_jsonl(path):
        pair = row["id"], row["arm"]
        if row.get("pass") != number or pair not in scheduled:
            continue
        # Appending a retry beside a bad historical score would create a duplicate.
        if reason := run_error(row):
            print(
                f"Review {pair[0]} {pair[1]} pass {number}: {reason}. "
                "Use --requeue-unclassified with --batch to quarantine rejected runs.",
                file=sys.stderr,
            )
            raise SystemExit(1)
        done.add(pair)
    return done


@dataclass(frozen=True)
class PassState:
    blocked: frozenset[str] = frozenset()
    needs_review: bool = False


def run_task(
    job: Job,
    *,
    arms: frozenset[str] = frozenset(B3_ARMS),
    run: Callable[..., str] = docker,
    measure_fn: Measure = measure,
    stop: Callable[[Path], None] | None = None,
    bridge: object = serve,
    state: PassState = PassState(),
) -> PassState:
    """Two attempts per invocation. The third harness failure publishes an exhausted row.

    A finished run is skipped, so the command can be run again to resume. A vendor failure
    (a usage limit or login) blocks that vendor's arms for the rest of the invocation and is
    returned, with the other vendors' arms still run. Review takes precedence over waiting.
    """
    task, batch, number = job.task, job.batch, job.number
    selected = [arm for arm in arms_for(task, number) if arm in arms]
    done = _done(batch, number, {(task.id, arm) for arm in selected})
    for arm in selected:
        if (task.id, arm) in done or _vendors(arm) & state.blocked:
            continue
        if reason := _unconfigured(arm, job.pins):
            print(f"Skipping {task.id} {reason}", file=sys.stderr)
            continue
        history = _prior(batch, task.id, arm, number)
        # Number every attempt for evidence, but only harness failures exhaust retries.
        harness = [row for row in history if row.get("cause", "harness") == "harness"]
        if len(harness) >= 3:
            _save(batch, task, arm, number, exhausted(str(harness[-1].get("reason", ""))))
            continue
        for attempt in (len(history) + 1, len(history) + 2):
            result = run_arm(
                job,
                arm,
                run=run,
                measure_fn=measure_fn,
                attempt=attempt,
                stop=stop,
                bridge=bridge,
            )
            if not isinstance(result, InvalidRun):
                _save(batch, task, arm, number, result)
                break
            if result.cause == "vendor":
                state = replace(state, blocked=state.blocked | {_blocked_by(arm, result)})
                break
            if result.cause == "unclassified":
                print(f"Unclassified client failure needs review: {task.id} {arm}", file=sys.stderr)
                state = replace(state, needs_review=True)
                break
            harness.append({"reason": result.reason})
            if len(harness) >= 3:
                _save(batch, task, arm, number, exhausted(result.reason))
                break
    return state


# EX_TEMPFAIL: some arms wait on a vendor; run the same command again later to resume.
VENDOR_WAIT = 75


def _require_complete(
    batch: Path, number: int, scheduled: set[tuple[str, str]], state: PassState
) -> None:
    missing = scheduled - _done(batch, number, scheduled)
    if missing:
        print(
            f"Incomplete pass {number}. {len(missing)} skipped or unfinished runs:", file=sys.stderr
        )
        for task_id, arm in sorted(missing):
            print(f"  {task_id} {arm}", file=sys.stderr)
    if state.needs_review:
        raise SystemExit(1)
    if state.blocked:
        print(f"Waiting on a vendor: {', '.join(sorted(state.blocked))}", file=sys.stderr)
        raise SystemExit(VENDOR_WAIT)
    if missing:
        raise SystemExit(1)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--local-state", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument(
        "--requeue-unclassified",
        action="store_true",
        help="quarantine rejected runs in --batch and exit without running any arms",
    )
    parser.add_argument("--only", default="")
    parser.add_argument("--arms", nargs="+", choices=B3_ARMS, default=B3_ARMS)
    parser.add_argument(
        "--pass", type=int, default=1, dest="pass_number", choices=(*PASSES, *EXTRA_PASSES)
    )
    return parser


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    if args.requeue_unclassified:
        if args.batch is None:
            parser.error("--requeue-unclassified requires --batch")
        print(f"Requeued {_requeue(args.batch)} runs.")
        return
    if not (args.runtime and args.home and args.tasks):
        parser.error("--runtime, --home and --tasks are required to run arms")
    pins = load_pins(args.runtime)
    items = read_jsonl(args.tasks)
    rows = [(item["id"], item["row"], item["question"]) for item in items]
    tasks = [
        replace(task, url=item.get("url", ""))
        for task, item in zip(number_tasks(rows), items, strict=True)
        if not args.only or task.id == args.only
    ]
    if not tasks:
        parser.error("no matching tasks")
    if args.dry_run:
        print(
            dry_run(tasks[0], args.runtime, args.home, pins, tuple(args.arms), args.pass_number),
            end="",
        )
        return
    if args.snapshot is None or args.batch is None:
        raise SystemExit("a live run needs --snapshot and --batch")
    number = args.pass_number
    scheduled = {(t, a) for t, a, _ in expected(number, tasks) if a in args.arms}
    pending = scheduled - _done(args.batch, number, scheduled)
    arms = frozenset(arm for _, arm in pending)
    grok = frozenset(arm for arm in arms if arm.startswith("gk_"))
    args.batch.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = PassState()
    if grok:
        try:
            b3_canary.guard(args.batch, tasks, number, "before")
        except b3_canary.CanaryFailure as failure:
            arms -= grok
            state = (
                PassState(blocked=frozenset({"gk"}))
                if failure.vendor_only
                else PassState(needs_review=True)
            )
            print(f"Skipping Grok arms. {failure}", file=sys.stderr)
    if not arms:
        _require_complete(args.batch, number, scheduled, state)
        return
    pin = json.loads((args.runtime / "pin.json").read_bytes())
    with containers.pass_endpoints(args.runtime, pin, args.batch) as (network, url):
        pins = replace(pins, network=network, searxng_url=url)
        for task in tasks:
            if arms.isdisjoint(arms_for(task, number)):
                continue
            state = run_task(
                Job(
                    task,
                    args.runtime,
                    args.home,
                    pins,
                    args.batch,
                    args.snapshot,
                    number,
                    args.local_state,
                ),
                arms=arms,
                state=state,
            )
    if grok & arms and "gk" not in state.blocked:
        b3_canary.guard(args.batch, tasks, number, "after")
    _require_complete(args.batch, number, scheduled, state)


if __name__ == "__main__":
    main()
