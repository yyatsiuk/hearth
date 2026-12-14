"""Validate a complete scored run against the frozen task order before counting."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self

from evals.capability.failure import validate_client_failure
from evals.capability.grade_rules import fenced_hashes
from evals.capability.invalid import Cause
from evals.capability.tasks import Digest, Outcome, Task, behaves_as, read_tasks
from evals.capability.tasks_progress import file_digest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ARMS = ("cc_hearth", "cc_builtin", "cc_shell", "cx_hearth", "cx_builtin")
ROWS = {
    "A1": "Documentation pages",
    "A2": "Shared links",
    "B1": "Pages that need JavaScript",
    "B2": "PDFs",
    "B3": "Data files",
    "B4": "Long pages",
    "B5": "Exact code blocks",
    "B6": "Release history",
    "B7": "Video captions",
    "C1": "Find the official page",
    "C2": "Missing page reported",
}
type Cut = Literal["none", "codex-50", "a-80"]
type Key = tuple[str, str, int]
Nat = Annotated[int, Field(ge=0)]
Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    @classmethod
    def read(cls, path: Path) -> list[Self]:
        rows = []
        with path.open(encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                try:
                    rows.append(cls.model_validate_json(line))
                except ValidationError as exc:
                    raise ValueError(f"{path.name} line {number}: invalid {cls.__name__}") from exc
        return rows


class Freeze(Record):
    codex_model: str = Field(min_length=1)
    codex_effort: str = Field(min_length=1)
    commit: str = Field(pattern=r"^[a-f0-9]{40}$")


class InvalidAttempt(Record):
    task: str = Field(min_length=1)
    arm: str = Field(min_length=1)
    step: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    origin: Literal["runner", "role"] | None = None
    cause: Cause | None = None
    check: str | None = None

    @property
    def role(self) -> str | None:
        # Old no-tool records stored the role as the arm, except grading and adjudication.
        if self.origin == "runner":
            return None
        if self.arm not in (*ARMS, "cx_cached"):
            return self.arm
        if self.origin == "role" or self.step in {"grader", "adjudicator"}:
            return self.step
        return None

    @property
    def counted_cause(self) -> str:
        if self.cause:
            return self.cause
        # Historic vendor checks also captured unclassified client failures.
        check = self.check or self.step
        if (
            check == "login"
            or self.reason == "login"
            or any(
                self.reason.endswith(reason)
                for reason in ("rate limit", "login error", "server error")
            )
        ):
            return "vendor"
        if check in {
            "credential",
            "cwd",
            "effort",
            "executable",
            "interrupted",
            "isolation",
            "model",
            "no-tools",
            "response",
        }:
            return "harness"
        return "unknown"


class Keyed(Record):
    id: str
    arm: str
    pass_number: int = Field(alias="pass", ge=1, le=3)

    @property
    def key(self) -> Key:
        return (self.id, self.arm, self.pass_number)


class Call(Record):
    characters: Nat | None


class AnswerHashes(Record):
    strict: Digest
    lenient: Digest


class Run(Keyed):
    row: str
    seconds: Seconds | None
    calls: tuple[Call, ...]
    turns: Nat | None
    total_tokens: Nat | None
    retry_browser: bool | None
    archived_copy: bool | None
    valid: bool
    budget_hit: bool
    call_failed: bool
    failure_cause: Literal["arm", "invalid_exhausted"] | None = None
    failure_tag: str | None = None
    answer: str | None = None
    answer_hashes: AnswerHashes | None = None
    cost_usd: Seconds | None = None


class GraderVote(Record):
    grade: Literal["CORRECT", "INCORRECT", "NOT_ATTEMPTED"]
    cause_correct: bool | None = None

    def agrees(self, other: "GraderVote") -> bool:
        # A cause disagreement goes to the blind queue, so it is a disagreement here too.
        return (self.grade, self.cause_correct) == (other.grade, other.cause_correct)


class HumanDecision(Record):
    outcome: Outcome
    reason: str = Field(min_length=1)


class ModelDecision(HumanDecision):
    vendor: str = Field(min_length=1)
    model: str = Field(min_length=1)


class Grade(Keyed):
    tasks_sha256: Digest
    row: str | None = None
    answer: str | None = None
    answer_hashes: AnswerHashes | None = None
    votes: tuple[GraderVote, ...] = ()
    script: Outcome | None = None
    exhausted_grader: str | None = None
    human_decision: HumanDecision | None = None
    model_decision: ModelDecision | None = None
    outcome: Outcome
    call_failed: bool | None = None
    budget_hit: bool | None = None
    failure_cause: Literal["arm", "invalid_exhausted"] | None = None
    failure_tag: str | None = None
    lenient_correct: bool | None = None
    cause_correct: bool | None = None
    heading_capture: Literal["failed"] | None = None


@dataclass(frozen=True)
class Trial:
    task: Task
    run: Run
    grade: Grade

    @property
    def correct(self) -> bool:
        return self.grade.outcome == "CORRECT"


def unique[T: Keyed](rows: list[T]) -> dict[Key, T]:
    index = {row.key: row for row in rows}
    if len(index) != len(rows):
        raise ValueError("duplicate task, arm and pass")
    return index


def schedule(tasks: list[Task], cut: Cut, fixture: bool) -> set[Key]:
    counts: Counter[str] = Counter(t.row for t in tasks)
    if set(counts) != set(ROWS) or len({t.id for t in tasks}) != len(tasks):
        raise ValueError("the task file needs every protocol row and unique IDs")
    planned_a = 40 if cut == "a-80" else 50
    if not fixture and any(counts[r] != (planned_a if r[0] == "A" else 10) for r in ROWS):
        raise ValueError("task counts differ from the frozen design")
    keys: set[Key] = set()
    per_row: Counter[str] = Counter()
    for t in tasks:
        per_row[t.row] += 1
        is_a = t.row.startswith("A")
        for arm in ARMS:
            if cut != "none" and arm.startswith("cx_") and is_a and per_row[t.row] > 25:
                continue
            keys.add((t.id, arm, 1))
            if arm in ARMS[:2] and is_a and per_row[t.row] <= 25:
                keys.update((t.id, arm, p) for p in (2, 3))
    return keys


def check_answer(run: Run, grade: Grade) -> None:
    if run.answer is None and (
        behaves_as(run.row) != "B5" or "answer_hashes" not in run.model_fields_set
    ):
        raise ValueError(f"missing final answer at {run.key}")
    if grade.answer is not None and grade.answer != run.answer:
        raise ValueError(f"grade and run have different answers at {run.key}")
    if behaves_as(run.row) == "B5" and "answer_hashes" in grade.model_fields_set:
        hashes = run.answer_hashes
        if run.answer is not None:
            pair = fenced_hashes(run.answer)
            hashes = AnswerHashes(strict=pair[0], lenient=pair[1]) if pair else None
        if hashes != grade.answer_hashes:
            raise ValueError(f"grade and run have different code hashes at {run.key}")


def load(
    tasks_path: Path, runs_path: Path, grades_path: Path, cut: Cut, fixture: bool
) -> list[Trial]:
    tasks = list(read_tasks(tasks_path).values())
    keys = schedule(tasks, cut, fixture)
    runs = unique(Run.read(runs_path))
    grades = unique(Grade.read(grades_path))
    if {g.tasks_sha256 for g in grades.values()} - {file_digest(tasks_path)}:
        raise ValueError("grades were made from a different task file than --tasks")
    for kind, actual in (("runs", set(runs)), ("grades", set(grades))):
        if actual != keys:
            raise ValueError(
                f"{kind}: {len(keys - actual)} missing and {len(actual - keys)} unexpected records"
            )
    task_by_id = {t.id: t for t in tasks}
    trials = []
    for key, run in runs.items():
        task = task_by_id[run.id]
        grade = grades[key]
        if not run.valid or task.row != run.row:
            raise ValueError(f"invalid run or mismatched row at {key}")
        check_answer(run, grade)
        if grade.row is not None and grade.row != task.row:
            raise ValueError(f"grade and task have different rows at {key}")
        validate_client_failure(run.call_failed, run.budget_hit, run.failure_cause, run.failure_tag)
        if grade.failure_cause != run.failure_cause or (
            run.failure_cause
            and (
                grade.outcome != "NO ANSWER"
                or grade.failure_tag != run.failure_tag
                or grade.call_failed is not True
                or grade.budget_hit is not False
            )
        ):
            raise ValueError(f"grade differs from final failed client invocation at {key}")
        if run.budget_hit and grade.outcome != "NO ANSWER":
            raise ValueError(f"budget hit must score NO ANSWER at {key}")
        if grade.human_decision and grade.model_decision:
            raise ValueError(f"grade names two final adjudicators at {key}")
        adjudication = grade.human_decision or grade.model_decision
        if adjudication and grade.outcome != adjudication.outcome:
            raise ValueError(f"grade differs from adjudication at {key}")
        trials.append(Trial(task, run, grade))
    return trials
