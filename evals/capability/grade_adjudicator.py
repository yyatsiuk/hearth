"""A fresh, arm-blind no-tools Opus decision, with no access to the first two votes."""

import hashlib
import json
from pathlib import Path

from evals.capability.grade_model import VERDICTS, Vote, grading_instruction
from evals.capability.invalid import Checked
from evals.capability.tasks import Record
from pydantic import BaseModel, ConfigDict, Field

INSTRUCTION = (
    '\nDecide independently. Return a JSON object with exactly three keys: "grade" '
    '("CORRECT", "INCORRECT" or "NOT_ATTEMPTED"), "reason" (one sentence applying this '
    'rubric) and "cause_correct" (as this task requires above).'
)


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    url: str
    title: str | None
    heading: str | None


class BlindCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    review_id: str = Field(min_length=1)
    question: str
    gold: str
    locator: str
    accepted: tuple[str, ...]
    answer: str
    expected_page: Evidence | None = None
    answered_page: Evidence | None = None
    cause: str | None = None
    restored_answers: tuple[str, ...] = ()


class ReasonedVote(Vote):
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


def digest(case: Record) -> str:
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()


def validate_queue(grades: list[Record], queue: list[Record]) -> None:
    pending = {row["review_id"]: row for row in grades if row["outcome"] is None}
    ids = {row["review_id"] for row in queue}
    if ids != pending.keys() or len(queue) != len(ids):
        raise ValueError("the blind queue must contain exactly one item per pending grade")
    for item in queue:
        case = BlindCase.model_validate(item)
        # A pending grade without its digest cannot show the queue holds the graders' evidence.
        if digest(item) != pending[case.review_id].get("blind_sha256"):
            raise ValueError("blind evidence does not match its recorded disagreement")


def model_vote(item: Record, invoke: Checked, runtime: Path) -> Record:
    case = BlindCase.model_validate(item)
    unreadable = "cause" in case.model_fields_set
    instruction = grading_instruction(
        INSTRUCTION,
        unreadable=unreadable,
        restored=bool(case.restored_answers),
        official=case.expected_page is not None,
    )
    payload = case.model_dump(mode="json", exclude_unset=True, exclude={"review_id"})
    vote = invoke.model_json(
        "opus",
        instruction,
        payload,
        runtime,
        lambda reply: ReasonedVote.model_validate(reply, context={"unreadable": unreadable}),
    )
    return {
        "review_id": case.review_id,
        "outcome": VERDICTS[vote.grade],
        "reason": vote.reason,
        "cause_correct": vote.cause_correct,
    }
