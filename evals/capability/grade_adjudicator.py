"""A fresh, arm-blind no-tools Opus decision, with no access to the first two votes."""

import hashlib
import json
from pathlib import Path

from evals.capability.grade_model import OFFICIAL, RUBRIC, UNREADABLE, VERDICTS, Vote
from evals.capability.invalid import Checked
from evals.capability.tasks import Record
from pydantic import BaseModel, ConfigDict, Field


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
    rubric = RUBRIC
    if "cause" in case.model_fields_set:
        rubric += "\n" + UNREADABLE
        if case.restored_answers:
            rubric += " Also accept a documented restored answer when the target became readable."
    if case.expected_page:
        rubric += "\n" + OFFICIAL
    instruction = rubric + (
        '\nDecide independently. Return JSON with grade ("CORRECT", "INCORRECT", or '
        '"NOT_ATTEMPTED"), a one-sentence reason applying this rubric, and cause_correct '
        "(boolean for missing or walled pages, null otherwise)."
    )
    payload = case.model_dump(mode="json", exclude_unset=True, exclude={"review_id"})
    vote = invoke.model_json(
        "opus",
        instruction,
        payload,
        runtime,
        lambda reply: ReasonedVote.model_validate(
            reply, context={"unreadable": "cause" in case.model_fields_set}
        ),
    )
    return {
        "review_id": case.review_id,
        "outcome": VERDICTS[vote.grade],
        "reason": vote.reason,
        "cause_correct": vote.cause_correct,
    }
