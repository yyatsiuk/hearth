"""Run one benchmark 3 task through its arms. Dry-run prints argv and masks secrets."""

import argparse
import json
import shlex
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from evals.capability import b3_canary
from evals.capability.b3_codex import require_effort
from evals.capability.b3_plan import BenchTask, arms_for, number_tasks, plan
from evals.capability.b3_services import Service, arm_services
from evals.capability.commands import B3_ARMS, PROMPT, Pins, command
from evals.capability.container_lease import docker
from evals.capability.invalid import InvalidRun, record
from evals.capability.isolation import CODEX
from evals.capability.mcp_bridge import serve
from evals.capability.runner import exhausted, pause_between_runs, stop_own
from evals.capability.runtime import load_pins, measure

Measure = Callable[..., dict[str, object]]

_HOST = frozenset({"cc_hearth3", "cc_hearth_public", "cc_playwright_ext"})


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
    if arm in _HOST and not current.mcp_url:
        current = replace(current, mcp_url="http://capbench-mcp:9/mcp")
    if arm == "cc_crawl4ai" and not current.mcp_config:
        current = replace(
            current,
            mcp_config="/run/secrets/crawl4ai-mcp.json",
            mcp_env=current.mcp_env or "/capbench-crawl4ai.env",
        )
    return current


def dry_run(task: BenchTask, runtime: Path, home: Path, pins: Pins) -> str:
    """Every arm's argv for this task. Secrets longer than 8 characters are masked."""
    prompt = PROMPT + "\n\n" + task.question
    scheduled = " ".join(arm for _, arm in plan([task], 1))
    lines = [f"scheduled {scheduled}"]
    scratch = Path("/capbench-scratch")
    for arm in B3_ARMS:
        argv = command(arm, runtime, home, _pins_for(arm, pins), prompt, scratch)
        lines.append(arm)
        lines.append(shlex.join(mask(argv, pins.mcp_token)))
    return "\n".join(lines) + "\n"


def _save(batch: Path, task: BenchTask, arm: str, number: int, data: dict[str, object]) -> None:
    path = batch / "runs.jsonl"
    lines = path.read_text().splitlines() if path.exists() else []
    prior = [json.loads(line) for line in lines if line.strip()]
    row = {
        **data,
        "id": task.id,
        "row": task.row,
        "arm": arm,
        "pass": number,
        "finished_at": datetime.now(UTC).isoformat(),
    }
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(item) + "\n" for item in [*prior, row]))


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
    transcript = job.batch / "transcripts" / f"{job.task.id}-{arm}.jsonl"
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
        with arm_services(
            service,
            run=run,
            stop=stop or (lambda path: stop_own(job.runtime, path)),
            bridge=bridge,
        ) as ready:
            return measure_fn(
                arm, job.runtime, job.home, ready.pins, prompt, transcript, ready.shared
            )
    except InvalidRun as exc:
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
        )
        return exc


def _prior(batch: Path, task_id: str, arm: str) -> list[dict[str, object]]:
    path = batch / "invalid-runs.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, object]] = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        same = row.get("task") == task_id and row.get("arm") == arm
        if same and row.get("origin", "runner") == "runner":
            rows.append(row)
    return rows


def run_task(
    job: Job,
    *,
    run: Callable[..., str] = docker,
    measure_fn: Measure = measure,
    stop: Callable[[Path], None] | None = None,
    bridge: object = serve,
) -> None:
    """Two attempts per invocation. The third invalid attempt publishes an exhausted row."""
    task, batch, number = job.task, job.batch, job.number
    for arm in arms_for(task, number):
        history = _prior(batch, task.id, arm)
        if len(history) >= 3:
            _save(batch, task, arm, number, exhausted(str(history[-1].get("reason", ""))))
            continue
        for attempt in (len(history) + 1, len(history) + 2):
            if attempt > 3:
                break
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
            history.append({"reason": result.reason})
            if len(history) >= 3:
                _save(batch, task, arm, number, exhausted(result.reason))
                break


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--batch", type=Path)
    parser.add_argument("--local-state", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--pass", type=int, default=1, dest="pass_number", choices=(1, 2))
    args = parser.parse_args()
    pins = load_pins(args.runtime)
    require_effort(pins, CODEX)
    rows = [
        (item["id"], item["row"], item["question"])
        for item in (
            json.loads(line) for line in args.tasks.read_text().splitlines() if line.strip()
        )
    ]
    tasks = [task for task in number_tasks(rows) if not args.only or task.id == args.only]
    if args.dry_run:
        print(dry_run(tasks[0], args.runtime, args.home, pins), end="")
        return
    if args.snapshot is None or args.batch is None:
        raise SystemExit("a live run needs --snapshot and --batch")
    b3_canary.guard(args.batch, tasks, args.pass_number, "before")
    for task in tasks:
        pause_between_runs()
        run_task(
            Job(
                task,
                args.runtime,
                args.home,
                pins,
                args.batch,
                args.snapshot,
                args.pass_number,
                args.local_state,
            )
        )
    b3_canary.guard(args.batch, tasks, args.pass_number, "after")


if __name__ == "__main__":
    main()
