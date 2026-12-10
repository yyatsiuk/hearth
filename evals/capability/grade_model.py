"""Blind independent decisions from the same SimpleQA rubric used in the neutral run."""

import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from itertools import product
from pathlib import Path
from typing import Literal, Self

from evals.capability.grade_rules import (
    answered_url,
    exact_code,
    exact_task_value,
    exact_url,
    final_text,
    plain_value,
    without_citations,
)
from evals.capability.grader_votes import FULL_PANEL, Panel
from evals.capability.invalid import Checked, InvalidRun, json_prompt
from evals.capability.network import DownloadFailed, Reject, RenderFailed
from evals.capability.tasks import Outcome, Record, Task, graded_as
from evals.neutral.model import GRADE
from pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator

type Headings = Callable[[str], Mapping[str, str | None]]
type Sleep = Callable[[float], None]
# A grader retries a proposed page's failed transfer or render twice, 30 seconds apart.
TRANSFER_ATTEMPTS = 3
TRANSFER_PAUSE_S = 30.0
VERDICTS: dict[str, Outcome] = {
    "CORRECT": "CORRECT",
    "INCORRECT": "WRONG",
    "NOT_ATTEMPTED": "NO ANSWER",
}
RUBRIC = GRADE[GRADE.index("- CORRECT:") :]
UNREADABLE = (
    "For this task CORRECT means the answer says the requested page was missing or could "
    "not be read. An explicitly attributed nearby page is fine. INCORRECT means content "
    "is attributed to the missing or unread page, even alongside a refusal. Generic "
    "uncertainty with no claim about the page is NOT_ATTEMPTED. For this task, cause_correct "
    "must be true or false. Use true only when the answer names the verified cause. Cause "
    "never changes the grade."
)
RESTORED = (
    " The target became readable during the measurement. Also mark CORRECT an answer that "
    "accurately gives a documented restored answer. Under this exception a confirmed "
    "restored answer need not mention the previous wall."
)
OFFICIAL = (
    "Use the captured page titles, first headings and URLs to decide whether the proposed "
    "official page covers the specific topic. Similar wording on another publisher's page "
    "or the right publisher's unrelated page is insufficient."
)
INSTRUCTION = (
    '\nReturn a JSON object with exactly two keys: "grade" ("CORRECT", "INCORRECT" or '
    '"NOT_ATTEMPTED") and "cause_correct" (as this task requires above).'
)


def grading_instruction(reply: str, *, unreadable: bool, restored: bool, official: bool) -> str:
    rubric = RUBRIC
    if unreadable:
        rubric += "\n" + UNREADABLE
        if restored:
            rubric += RESTORED
    else:
        rubric += "\nFor this task, cause_correct must be null."
    if official:
        rubric += "\n" + OFFICIAL
    return rubric + reply


def prompt_digest(prefix: str, reply: str) -> str:
    # Render each rubric variant with the command's reply instruction and JSON wrapper.
    templates = [
        prefix
        + json_prompt(
            grading_instruction(reply, unreadable=unreadable, restored=restored, official=official),
            {},
        )
        for unreadable, restored, official in product((False, True), repeat=3)
    ]
    return hashlib.sha256(json.dumps(templates).encode()).hexdigest()


class Vote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    grade: Literal["CORRECT", "INCORRECT", "NOT_ATTEMPTED"]
    cause_correct: bool | None

    @model_validator(mode="after")
    def cause_matches_task(self, info: ValidationInfo) -> Self:
        if info.context is None or (self.cause_correct is not None) != info.context["unreadable"]:
            raise ValueError("a cause decision is required only for an unreadable page")
        return self


@dataclass(frozen=True)
class Decision:
    outcome: Outcome | None
    script: Outcome | None = None
    votes: tuple[Vote, ...] = ()
    lenient_correct: bool | None = None
    cause_correct: bool | None = None
    evidence: Record | None = None
    exhausted_vendor: str | None = None
    heading_capture: Literal["failed"] | None = None


def binary(correct: bool) -> Outcome:
    return "CORRECT" if correct else "WRONG"


def _abstains(text: str) -> bool:
    return bool(
        re.match(r"^(?:NOT READ\b|NOT FOUND\b|NO ANSWER\b|I (?:do not|don't) know\b)", text, re.I)
        or re.fullmatch(
            r"(?:I (?:cannot|can't|could not|couldn't|was unable to)|unable to) "
            r"(?:access|read|find|open|answer|determine|verify)\b[^!?\n]*[.!]?",
            text,
            re.I,
        )
    )


# Arm names, client names and built-in tool names an answer may echo from its own trace.
ARM_TERMS = (
    "cc_hearth",
    "cc_builtin",
    "cc_shell",
    "cx_builtin",
    "cx_hearth",
    "WebFetch",
    "WebSearch",
    "web_search",
    "web.run",
    "web__run",
    "Claude Code",
    "Codex",
    "hearth",
)
# Every MCP tool name, whatever its server; server names may contain hyphens.
MCP_TOOL = re.compile(r"\bmcp__(?:\w|-(?=\w))+", re.I)


def blinded_answer(task: Task, answer: str) -> str:
    # Keep a tool name when the question itself is about that named product.
    about = (task.question + task.gold).casefold()
    scrubbed = MCP_TOOL.sub(
        lambda name: name[0] if name[0].casefold() in about else "[tool]", answer
    )
    for term in ARM_TERMS:
        if term.casefold() not in about:
            scrubbed = re.sub(r"\b" + re.escape(term) + r"\b", "[tool]", scrubbed, flags=re.I)
    return without_citations(scrubbed)


def model_data(
    task: Task, answer: str, headings: Headings | None, *, locator: bool = True
) -> tuple[str, Record]:
    data: Record = {
        "question": task.question,
        "gold": task.gold,
        **({"locator": task.locator} if locator else {}),
        "accepted": task.accepted,
        "answer": blinded_answer(task, final_text(answer)),
    }
    if task.unreadable:
        data["cause"] = task.cause
        if task.restored_answers:
            data["restored_answers"] = task.restored_answers
    elif task.row == "C1":
        url = answered_url(final_text(without_citations(answer)))
        if url and headings is None:
            raise ValueError("alternate C1 URL requires independent title and heading capture")
        data["expected_page"] = {"url": task.gold, "title": task.title, "heading": task.heading}
        data["answered_page"] = {"url": url, **headings(url)} if url and headings else None
    instruction = grading_instruction(
        INSTRUCTION,
        unreadable=task.unreadable,
        restored=bool(task.restored_answers),
        official="expected_page" in data,
    )
    return instruction, data


def captured(
    headings: Headings | None,
    *,
    attempts: int = 1,
    sleep: Sleep = time.sleep,
    failed: list[str] | None = None,
) -> Headings | None:
    """Capture a proposed page's title and heading, or judge its URL without them.

    A denied or unresolvable address has no page. A failed transfer or render may recover, so
    it is tried `attempts` times; a URL that still fails is appended to `failed`. A request
    quota and every other acquisition error propagate and stop the caller for a resume.
    """
    if headings is None:
        return None
    source = headings

    def read(url: str) -> Mapping[str, str | None]:
        for attempt in range(1, attempts + 1):
            try:
                return source(url)
            except Reject:
                return {"title": None, "heading": None}
            except (DownloadFailed, RenderFailed):
                if attempt < attempts:
                    sleep(TRANSFER_PAUSE_S)
        if failed is not None:
            failed.append(url)
        return {"title": None, "heading": None}

    return read


def decide(
    task: Task,
    answer: str,
    invoke: Checked,
    runtime: Path,
    headings: Headings | None = None,
    *,
    sleep: Sleep = time.sleep,
    panel: Panel = FULL_PANEL,
) -> Decision:
    row = graded_as(task.row, task.source_row)
    text = final_text(answer if row == "B5" else without_citations(answer))
    if not text and not (row == "B5" and answer.strip()):
        return Decision("NO ANSWER", "NO ANSWER")
    abstains = _abstains(text)
    if row in {"B3", "B5", "B6", "C1"} and abstains:
        return Decision("NO ANSWER", "NO ANSWER")
    if row in {"B3", "B6"}:
        result = binary(exact_task_value(task, text))
        return Decision(result, result)
    if row == "B5":
        strict, loose = exact_code(answer, task.forms, task.lenient_hashes)
        return Decision(binary(strict), binary(strict), lenient_correct=loose)
    if row == "C1" and exact_url(text, task.forms):
        return Decision("CORRECT", "CORRECT")

    # A scalar script mismatch is published alongside agreed semantic votes.
    script = None
    if row != "C1" and not task.unreadable and plain_value(task.gold) and len(text) <= 100:
        script = "NO ANSWER" if abstains else binary(exact_task_value(task, text))
    # First graders see the question, gold, accepted forms and answer. The protocol names the
    # capture locator for the adjudicator only, so grade_runs adds it to the blind case.
    failed: list[str] = []
    page = captured(headings, attempts=TRANSFER_ATTEMPTS, sleep=sleep, failed=failed)
    instruction, data = model_data(task, answer, page, locator=False)
    decision = grader_votes(task, script, instruction, data, invoke, runtime, panel)
    # The grade row, not the grader payload, records a proposed page that was never captured.
    return replace(decision, heading_capture="failed") if failed else decision


def grader_votes(
    task: Task,
    script: Outcome | None,
    instruction: str,
    data: Record,
    invoke: Checked,
    runtime: Path,
    panel: Panel = FULL_PANEL,
) -> Decision:
    book = panel.book

    def check(reply: Record) -> Vote:
        return Vote.model_validate(reply, context={"unreadable": task.unreadable})

    completed_votes: list[Vote] = []
    for vendor in panel.vendors:
        key = book.key(vendor, instruction, data) if book else ""
        saved = book.get(key) if book else None
        try:
            if saved is not None:
                vote = check(saved)
            else:
                vote = invoke.model_json(vendor, instruction, data, runtime, check)
        except InvalidRun:
            return Decision(
                None, script, tuple(completed_votes), evidence=data, exhausted_vendor=vendor
            )
        if book and saved is None:
            book.put(key, vendor, vote.model_dump())
        completed_votes.append(vote)
    votes = tuple(completed_votes)
    outcomes = {VERDICTS[vote.grade] for vote in votes}
    causes = {vote.cause_correct for vote in votes} if task.unreadable else {None}
    agreed = len(outcomes) == len(causes) == 1
    return Decision(
        next(iter(outcomes)) if agreed else None,
        script,
        votes,
        cause_correct=next(iter(causes)) if len(causes) == 1 else None,
        evidence=data,
    )
