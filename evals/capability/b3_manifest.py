"""Check Benchmark 3 runs and final grades against the frozen task order."""

import argparse
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evals.capability.b3_plan import BenchTask, arms_for, number_tasks
from evals.capability.invalid import unclassified
from evals.capability.tasks import Record, read_jsonl
from evals.capability.tasks_progress import file_digest

type Key = tuple[str, str, int]
PASSES = (1, 2)
# Pass 3 (PROTOCOL-3, 2026-12-14) runs Playwright in its own browser on the W rows, in batches
# of its own; the main plan and its manifests stay passes 1 and 2.
EXTRA_PASSES = (3,)


def expected(plan: Iterable[int] | int, tasks: Sequence[BenchTask]) -> set[Key]:
    """Schedule the requested passes from the original, already numbered draw."""
    passes = (plan,) if isinstance(plan, int) else plan
    return {
        (task.id, arm, number)
        for number in passes
        for task in tasks
        for arm in arms_for(task, number)
    }


def _name(row: Record, field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not re.fullmatch(r"[\w.-]+", value):
        raise ValueError(f"missing or invalid {field}")
    return value


def _tasks(path: Path) -> list[BenchTask]:
    # The schedule needs only these two columns. Do not pass prompts to the report.
    rows = [(_name(t, "id"), _name(t, "row"), "") for t in read_jsonl(path)]
    if not rows or len({task for task, _, _ in rows}) != len(rows):
        raise ValueError("expected a nonempty task file with unique IDs")
    return number_tasks(rows)


def key(row: Record) -> Key:
    number = row.get("pass")
    if type(number) is not int:
        raise ValueError("missing or invalid pass number")
    return _name(row, "id"), _name(row, "arm"), number


def run_error(run: Record) -> str | None:
    if unclassified(run):
        return "unclassified client failure"
    return None if run.get("valid") is True else "invalid run"


def grade_error(grade: Record) -> str | None:
    if unclassified(grade):
        return "unclassified client failure"
    if grade.get("valid", True) is not True:
        return "invalid grade"
    if "preview_graders" in grade:
        return "preview grade"
    if grade.get("outcome") not in ("CORRECT", "WRONG", "NO ANSWER"):
        return "invalid or pending outcome"
    return None


def _issue(reason: str, item: Key) -> str:
    task, arm, number = item
    return f"{reason}\t{task}\t{arm}\t{number}"


@dataclass(frozen=True)
class Manifest:
    rows: dict[str, str]
    planned: set[Key]
    runs: set[Key]
    grades: set[Key]
    problems: tuple[str, ...]

    def report(self) -> str:
        lines = ["group\tname\texpected\trun\tvalid-graded"]
        groups = (self.planned, self.runs, self.grades)
        for label in ("arm", "row"):
            counts = [
                Counter(arm if label == "arm" else self.rows[task] for task, arm, _ in group)
                for group in groups
            ]
            for name in sorted(counts[0]):
                values = "\t".join(str(count[name]) for count in counts)
                lines.append(f"{label}\t{name}\t{values}")
        return "\n".join([*lines, *self.problems])


def _check(
    kind: str,
    records: list[Record],
    planned: set[Key],
    rows: dict[str, str],
    digest: str,
    runs_sha256: str | None = None,
) -> tuple[set[Key], list[str]]:
    seen: set[Key] = set()
    valid: set[Key] = set()
    problems: list[str] = []
    # Exclude both owners of shared evidence, including in a partial analysis.
    paths = Counter(
        path for row in records if isinstance(path := row.get("transcript_path"), str) and path
    )
    for record in records:
        item = key(record)
        path = record.get("transcript_path")
        reason = None
        if item in seen:
            reason = f"duplicate {kind}"
        elif item not in planned:
            reason = f"extra {kind}"
        elif record.get("row", rows[item[0]]) != rows[item[0]]:
            reason = f"mismatched {kind} row"
        elif record.get("tasks_sha256", digest) != digest:
            reason = f"{kind} from a different task file"
        elif kind == "grade" and record.get("runs_sha256") != runs_sha256:
            reason = "grade missing stamp or from a different runs file"
        elif kind == "run" and isinstance(path, str) and paths[path] > 1:
            reason = "shared transcript_path"
        else:
            reason = grade_error(record) if kind == "grade" else run_error(record)
        seen.add(item)
        if reason:
            problems.append(_issue(reason, item))
            valid.discard(item)
        else:
            valid.add(item)
    problems.extend(_issue(f"missing {kind}", item) for item in sorted(planned - seen))
    return valid, problems


def check(
    tasks_path: Path,
    runs_path: Path,
    grades: list[Record] | None,
    passes: tuple[int, ...] = PASSES,
) -> Manifest:
    """None checks runs only. An empty grade file still means every grade is missing."""
    tasks = _tasks(tasks_path)
    rows = {task.id: task.row for task in tasks}
    planned = expected(passes, tasks)
    digest = file_digest(tasks_path)
    runs, run_errors = _check("run", read_jsonl(runs_path), planned, rows, digest)
    if grades is None:
        return Manifest(rows, planned, runs, set(), tuple(run_errors))
    final, grade_errors = _check("grade", grades, planned, rows, digest, file_digest(runs_path))
    return Manifest(rows, planned, runs, final, (*run_errors, *grade_errors))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--grades", type=Path)
    parser.add_argument(
        "--require",
        action="store_true",
        help="require exactly the scheduled runs, checking grades only if supplied",
    )
    parser.add_argument(
        "--pass",
        type=int,
        action="append",
        dest="passes",
        choices=(*PASSES, *EXTRA_PASSES),
        help="passes to expect (default: the main plan's passes 1 and 2)",
    )
    args = parser.parse_args()
    try:
        grades: list[Record] | None = None if args.require else []
        if args.grades:
            grades = read_jsonl(args.grades)
        manifest = check(args.tasks, args.runs, grades, tuple(args.passes or PASSES))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(manifest.report())
    if manifest.problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
