"""Grade valid runs and export disagreements for independent, arm-blind adjudication."""

import argparse
import json
import secrets
import sys
import time
from datetime import date
from pathlib import Path

from evals.capability import grade_adjudicator, grade_model
from evals.capability.failure import failure_tag, result_text, validate_client_failure
from evals.capability.grade_adjudicator import digest, model_vote, validate_queue
from evals.capability.grade_model import VERDICTS, Decision, Headings, Sleep, decide
from evals.capability.grade_rules import fenced_hashes
from evals.capability.grader_votes import FULL_PANEL, GRADERS, Panel, VoteBook
from evals.capability.invalid import Checked, require_classified
from evals.capability.isolation import OPUS
from evals.capability.tasks import (
    Invoke,
    Outcome,
    Record,
    Task,
    behaves_as,
    read_jsonl,
    read_tasks,
    write_jsonl,
)
from evals.capability.tasks_progress import completed, file_digest
from pydantic import BaseModel, ConfigDict, Field

PUBLIC_RUN = (
    "id",
    "row",
    "arm",
    "pass",
    "answer",
    "seconds",
    "calls",
    "turns",
    "raw_turns",
    "model_usage",
    "total_tokens",
    "retry_browser",
    "archived_copy",
    "crawl4ai_stealth",
    "budget_hit",
    "valid",
    "call_failed",
    "failure_cause",
    "cost",
    "cost_usd",
)


class HumanVote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    review_id: str
    outcome: Outcome
    reason: str = Field(min_length=1)
    cause_correct: bool | None = None


def blind_order(queue: list[Record]) -> list[Record]:
    """Shuffle once: review IDs are random, so a resumed grade rewrites the same queue."""
    return sorted(queue, key=lambda case: case["review_id"])


def bind_tasks(grades: list[Record], tasks: Path, runs_sha256: str) -> list[Record]:
    """Bind each verdict to the task file and the runs used for this measurement."""
    stamps = {"tasks_sha256": file_digest(tasks), "runs_sha256": runs_sha256}
    return [row | stamps for row in grades]


def _validate_runs(tasks: dict[str, Task], runs: list[Record]) -> None:
    seen: set[tuple[str, str, int]] = set()
    for run in runs:
        key = run["id"], run["arm"], run["pass"]
        if key in seen:
            raise ValueError(f"duplicate run {key}")
        seen.add(key)
        if run.get("valid") is not True:
            raise ValueError(f"invalid or unverified run {key}; exclude from scoring and rerun")
        if run["row"] != tasks[run["id"]].row:
            raise ValueError(f"task row mismatch {key}")
        if any(type(run[field]) is not bool for field in ("call_failed", "budget_hit")):
            raise ValueError(f"missing call or budget status {key}")
        require_classified(run)
        validate_client_failure(
            run["call_failed"], run["budget_hit"], run.get("failure_cause"), run.get("failure_tag")
        )
        if not isinstance(run["answer"], str):
            raise ValueError(f"expected final answer text {key}")


def _tool_results(run: Record) -> str:
    if not run.get("transcript_path"):
        return ""
    return "\n".join(result_text(event) for event in read_jsonl(Path(run["transcript_path"])))


def _grounding(run: Record) -> Record:
    # Before tool attribution, grounded used a different rule. An explicit null tool is current.
    grounded = run.get("grounded") if "grounded_tool" in run else None
    return {"grounded": grounded, "grounded_tool": run.get("grounded_tool")}


def grade_runs(
    tasks: dict[str, Task],
    runs: list[Record],
    invoke: Invoke,
    runtime: Path,
    headings: Headings | None = None,
    *,
    sleep: Sleep = time.sleep,
    panel: Panel = FULL_PANEL,
) -> tuple[list[Record], list[Record]]:
    """Grade valid runs. With fewer graders than GRADERS the grades are a labelled preview."""
    _validate_runs(tasks, runs)
    grades, queue = [], []
    for run in runs:
        task = tasks[run["id"]]
        if run["budget_hit"] or run["call_failed"]:
            verdict = Decision("NO ANSWER", "NO ANSWER")
        else:
            verdict = decide(
                task,
                run["answer"],
                Checked(invoke, task.id, run["arm"], "grader"),
                runtime,
                headings,
                sleep=sleep,
                panel=panel,
            )
        grade: Record = {
            **{k: run[k] for k in PUBLIC_RUN if k in run},
            **_grounding(run),
            "outcome": verdict.outcome,
            "script": verdict.script,
            "votes": [vote.model_dump() for vote in verdict.votes],
            "lenient_correct": verdict.lenient_correct,
            "cause_correct": verdict.cause_correct,
        }
        if verdict.exhausted_vendor is not None:
            grade["exhausted_grader"] = verdict.exhausted_vendor
        if panel.preview:
            grade["preview_graders"] = list(panel.vendors)
        if verdict.heading_capture is not None:
            grade["heading_capture"] = verdict.heading_capture
        if behaves_as(task.row) == "B5":
            # An agent may reproduce the entire third-party block. Publish comparable
            # hashes for that answer and keep its original text in the private run file.
            hashes = fenced_hashes(grade.pop("answer"))
            grade["answer_hashes"] = (
                dict(zip(("strict", "lenient"), hashes, strict=True)) if hashes else None
            )
        signals = (
            _tool_results(run)
            if verdict.outcome != "CORRECT" and not run["call_failed"] and not run["budget_hit"]
            else ""
        )
        if verdict.outcome is None:
            review_id = secrets.token_hex(16)
            grade["review_id"] = review_id
            grade["needs_cause"] = task.unreadable
            grade["pending_failure"] = {
                outcome: failure_tag(run, outcome, signals) for outcome in ("WRONG", "NO ANSWER")
            }
            case = {"review_id": review_id, **(verdict.evidence or {}), "locator": task.locator}
            grade["blind_sha256"] = digest(case)
            queue.append(case)
        else:
            grade["failure_tag"] = failure_tag(run, verdict.outcome, signals)
        grades.append(grade)
    return grades, blind_order(queue)


def adjudicate(
    grades: list[Record], decisions: list[Record], *, by_model: bool = False
) -> list[Record]:
    votes = [HumanVote.model_validate(row) for row in decisions]
    by_id = {vote.review_id: vote for vote in votes}
    pending = [row["review_id"] for row in grades if row["outcome"] is None]
    if len(by_id) != len(votes) or len(pending) != len(by_id) or set(pending) != set(by_id):
        raise ValueError("one decision required for each and only each pending blind case")
    final = []
    for row in grades:
        if row["outcome"] is not None:
            final.append(row)
            continue
        vote = by_id[row["review_id"]]
        if row.get("needs_cause") and vote.cause_correct is None:
            raise ValueError("supply cause_correct for the unreadable-page case")
        decision = vote.model_dump(exclude={"review_id"})
        if by_model:
            decision.update(vendor="claude", model=OPUS)
        final.append(
            {
                **{k: v for k, v in row.items() if k != "pending_failure"},
                "outcome": vote.outcome,
                "cause_correct": vote.cause_correct,
                "failure_tag": row["pending_failure"].get(vote.outcome),
                "model_decision" if by_model else "human_decision": decision,
            }
        )
    return final


def _adjudicate_cli() -> None:
    parser = argparse.ArgumentParser(description=adjudicate.__doc__)
    for name in ("grades", "queue", "decisions", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(sys.argv[2:])
    grades = read_jsonl(args.grades)
    # The person decides from the blind queue; bind those decisions to the graders' evidence.
    validate_queue(grades, read_jsonl(args.queue))
    final = adjudicate(grades, read_jsonl(args.decisions))
    write_jsonl(args.out, final)
    print(json.dumps(agreement(final)))


def _adjudicate_model_cli() -> None:
    parser = argparse.ArgumentParser(
        description="Resolve the blind queue with pinned no-tools Opus"
    )
    for name in ("grades", "queue", "runtime", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(sys.argv[2:])
    if args.out.resolve() in {args.grades.resolve(), args.queue.resolve()}:
        parser.error("keep the original pending grades and blind queue")
    grades, queue = read_jsonl(args.grades), read_jsonl(args.queue)
    validate_queue(grades, queue)
    from evals.capability.runtime import NO_TOOLS_PREFIX, no_tools  # noqa: PLC0415 -- live command only

    identity = {
        "mode": "adjudicate-model",
        "prompt_sha256": grade_model.prompt_digest(NO_TOOLS_PREFIX, grade_adjudicator.INSTRUCTION),
        "vendor": "claude",
        "model": OPUS,
        "pin": file_digest(args.runtime / "pin.json"),
        "grades": file_digest(args.grades),
        "queue": file_digest(args.queue),
    }
    keys = {row["review_id"]: row for row in grades if row["outcome"] is None}

    def review(case: Record) -> Record:
        run = keys[case["review_id"]]
        return model_vote(
            case, Checked(no_tools, run["id"], run["arm"], "adjudicator"), args.runtime
        )

    decisions = completed(
        args.runtime,
        args.out,
        identity,
        queue,
        review,
    )
    final = adjudicate(grades, decisions, by_model=True)
    write_jsonl(args.out, final)
    print(json.dumps(agreement(final)))


def main() -> None:
    if sys.argv[1:2] == ["adjudicate-model"]:
        _adjudicate_model_cli()
        return
    if sys.argv[1:2] == ["adjudicate"]:
        _adjudicate_cli()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tasks", "runs", "runtime", "out", "queue"):
        parser.add_argument("--" + name, required=True, type=Path)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--headings", type=Path, help="independent JSONL: url,title,heading")
    sources.add_argument("--private", type=Path, help="independent collector working directory")
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument(
        "--graders",
        nargs="+",
        choices=GRADERS,
        default=list(GRADERS),
        help="fewer than all graders writes a labelled preview, never a final grade",
    )
    parser.add_argument(
        "--votes",
        type=Path,
        help="saved grader votes, reused instead of asking the same grader again",
    )
    args = parser.parse_args()
    vendors = tuple(vendor for vendor in GRADERS if vendor in args.graders)
    if args.out.resolve() == args.queue.resolve():
        parser.error("blind queue and public grades must use different files")
    from evals.capability.runtime import NO_TOOLS_PREFIX, no_tools  # noqa: PLC0415 -- live command only

    headings: Headings | None = None
    if args.headings:
        book = {
            row["url"]: {k: row[k] for k in ("title", "heading")}
            for row in read_jsonl(args.headings)
        }
        headings = book.__getitem__
    elif args.private:
        from evals.capability.pools import LiveSource  # noqa: PLC0415 -- live command only

        if not args.as_of:
            parser.error("--private requires --as-of")
        headings = LiveSource.open(args.private, args.as_of).headings
    runs_sha256 = file_digest(args.runs)
    tasks, runs = read_tasks(args.tasks), read_jsonl(args.runs)
    _validate_runs(tasks, runs)

    saved = VoteBook(args.votes, file_digest(args.runtime / "pin.json")) if args.votes else None
    panel = Panel(vendors, saved)

    def measure(run: Record) -> Record:
        grades, pending = grade_runs(tasks, [run], no_tools, args.runtime, headings, panel=panel)
        return {"grade": grades[0], "blind": pending}

    identity = {
        "grade_revision": 5,
        "prompt_sha256": grade_model.prompt_digest(NO_TOOLS_PREFIX, grade_model.INSTRUCTION),
        "tasks": file_digest(args.tasks),
        "runs": runs_sha256,
        "pin": file_digest(args.runtime / "pin.json"),
        "headings": file_digest(args.headings) if args.headings else None,
        "private": str(args.private.resolve()) if args.private else None,
        "as_of": str(args.as_of),
        **({"preview_graders": list(vendors)} if panel.preview else {}),
    }
    rows = completed(args.runtime, args.out, identity, runs, measure)
    # Resumed checkpoints may predate the grounding fields. Reuse the saved verdict.
    results = bind_tasks(
        [row["grade"] | _grounding(run) for row, run in zip(rows, runs, strict=True)],
        args.tasks,
        runs_sha256,
    )
    queue = blind_order([review for row in rows for review in row["blind"]])
    write_jsonl(args.queue, queue)
    write_jsonl(args.out, results)
    summary = agreement(results)
    print(json.dumps(summary))
    if summary["pending"]:
        print(
            f"{summary['pending']} of {len(runs)} runs still need adjudication. "
            "Pending grades and the blind queue were saved.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def _agree(first: Record, second: Record) -> bool:
    # A cause disagreement goes to the blind queue, so it is a disagreement here too.
    return (first["grade"], first.get("cause_correct")) == (
        second["grade"],
        second.get("cause_correct"),
    )


def agreement(grades: list[Record]) -> dict[str, int | float | None]:
    paired = [g["votes"] for g in grades if len(g["votes"]) == 2]
    n_agree = sum(_agree(*v) for v in paired)
    return {
        "model_pairs": len(paired),
        "model_pairs_agree": n_agree,
        "model_agreement_rate": n_agree / len(paired) if paired else None,
        "pending": sum(g["outcome"] is None for g in grades),
        "human_decisions": sum("human_decision" in g for g in grades),
        "model_decisions": sum("model_decision" in g for g in grades),
        "overridden_cases": sum(
            ("human_decision" in g or "model_decision" in g)
            and (
                any(VERDICTS[v["grade"]] != g["outcome"] for v in g["votes"])
                or (g["script"] is not None and g["script"] != g["outcome"])
                or any(v["cause_correct"] != g["cause_correct"] for v in g["votes"])
            )
            for g in grades
        ),
    }


if __name__ == "__main__":
    main()
