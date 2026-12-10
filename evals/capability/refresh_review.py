"""Record a person's independent capture when a frozen locator cannot be verified by script."""

from collections.abc import Sequence
from typing import Literal

from evals.capability.grade_rules import exact_task_value
from evals.capability.tasks import Digest, Record, ShortText, Task, behaves_as
from pydantic import AwareDatetime, BaseModel, ConfigDict


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    captured_at: AwareDatetime
    evidence_sha256: Digest
    reason: ShortText
    state: Literal["readable", "unreadable", "gone"]
    gold: ShortText | None = None
    lenient_hash: Digest | None = None
    cause: ShortText | None = None


def matches_gold(task: Task, value: str, forms: Sequence[str]) -> bool:
    if behaves_as(task.row) in {"B5", "C1"}:
        return value in forms
    return exact_task_value(task, value, forms)


def resolve(
    tasks: dict[str, Task], observations: list[Record], decisions: list[Record]
) -> list[Record]:
    records = [Review.model_validate(r) for r in decisions]
    reviews = {r.id: r for r in records}
    unresolved = [o["id"] for o in observations if o["status"] == "unverified"]
    if (
        len(reviews) != len(records)
        or len(unresolved) != len(records)
        or set(unresolved) != reviews.keys()
    ):
        raise ValueError("supply exactly one independent review per unverified observation")
    resolved = []
    for observation in observations:
        if observation["status"] != "unverified":
            resolved.append(observation)
            continue
        task = tasks[observation["id"]]
        review = reviews[task.id]
        fresh = dict(
            observation,
            checked_at=review.captured_at.isoformat(),
            manual_review={
                "original_check": observation,
                "reason": review.reason,
                "evidence_sha256": review.evidence_sha256,
            },
        )
        if review.state == "gone":
            if task.row in {"C2", "W3"}:
                raise ValueError("for a missing-page control record its confirmed unreadable cause")
            fresh.update(status="gone")
        else:
            _apply(task, review, fresh)
        resolved.append(fresh)
    return resolved


def _apply(task: Task, review: Review, fresh: Record) -> None:
    if review.state == "unreadable":
        if (
            not task.unreadable
            or not review.cause
            or (task.walled and review.cause not in {"login", "paywall"})
        ):
            raise ValueError("unreadable controls require the verified missing or wall cause")
        gold = task.gold
        fresh["cause"] = review.cause
    else:
        if review.gold is None:
            raise ValueError("readable capture requires a short answer")
        gold = review.gold
        if task.unreadable:
            fresh["restored"] = True
        if behaves_as(task.row) == "B5":
            # The same public schema checks the replacement strict and lenient hashes.
            Task.model_validate(
                task.model_dump() | {"gold": gold, "lenient_hashes": [review.lenient_hash]}
            )
            fresh["lenient_hash"] = review.lenient_hash
    fresh.update(gold=gold, status="valid" if matches_gold(task, gold, task.forms) else "changed")
