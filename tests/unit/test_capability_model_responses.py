"""Invalid structured replies are retried inside the same role and never enter a grade."""

import json
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.capability import invalid
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.grade import grade_runs
from evals.capability.grade_adjudicator import model_vote
from evals.capability.network import Reject
from evals.capability.refresh import check
from evals.capability.tasks import Record, read_jsonl

from tests.unit.test_capability_tasks import make_task, never_called, run_record


def test_invalid_json_and_inconsistent_cause_exhaust_grader_without_publishing_bad_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(invalid.time, "sleep", pauses.append)
    task = make_task()
    replies = iter(["private text instead of JSON", '{"grade":"CORRECT","cause_correct":true}'])

    def grade(vendor: str, prompt: str, runtime: Path) -> str:
        if vendor == "claude":
            return '{"grade":"CORRECT","cause_correct":null}'
        return next(replies)

    grades, queue = grade_runs({task.id: task}, [run_record(task)], grade, tmp_path)
    assert grades[0]["outcome"] is None and grades[0]["exhausted_grader"] == "grok"
    assert len(grades[0]["votes"]) == len(queue) == 1 and pauses == [21]
    rows = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert [(r["vendor"], r["check"], r["attempt"]) for r in rows] == [
        ("grok", "response", 1),
        ("grok", "response", 2),
    ]
    assert "private text" not in json.dumps([grades, queue, rows])


def test_author_and_checker_retry_schema_errors_but_honor_checked_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []
    monkeypatch.setattr(invalid.time, "sleep", pauses.append)
    writer = iter(['["private material"]', '{"question":"Which?", "gold":"3"}'])
    checker = iter(['{"ok":"false"}', '{"ok":false}'])

    def invoke(vendor: str, prompt: str, runtime: Path) -> str:
        if prompt.startswith(WRITER):
            return next(writer)
        assert prompt.startswith(CHECK)
        return next(checker)

    evidence = {
        "question": "Which?",
        "answer": "3",
        "blocks": ["Count 3"],
        "locator": "row 1",
        "valid_as_of": "2024-01-01",
    }
    with pytest.raises(Reject, match="cross-vendor check failed"):
        prepare(
            "B3",
            1,
            "https://invented.test",
            evidence,
            random.Random(4),
            invoke=invoke,
            runtime=tmp_path,
        )
    rows = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert [(r["arm"], r["attempt"]) for r in rows] == [("writer", 1), ("checker", 1)]
    assert pauses == [21, 21]


def test_adjudicator_retries_incomplete_schema_without_disclosing_unverified_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invalid.time, "sleep", lambda _: None)
    replies = iter(
        [
            '{"grade":"CORRECT","cause_correct":null}',
            '{"grade":"CORRECT","cause_correct":null,"reason":"It names birch."}',
        ]
    )
    invoke = invalid.Checked(lambda *_: next(replies), "A1-01", "cx_builtin", "adjudicator")
    decision = model_vote(
        {
            "review_id": "opaque",
            "question": "Which tree?",
            "answer": "Birch",
            "gold": "birch",
            "accepted": [],
            "locator": "char 0",
        },
        invoke,
        tmp_path,
    )
    assert decision["reason"] == "It names birch." and decision["outcome"] == "CORRECT"
    (row,) = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert row["vendor"] == "opus" and row["step"] == "adjudicator"


def test_refresh_retries_malformed_gold_but_empty_object_is_an_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(invalid.time, "sleep", lambda _: None)
    task = make_task()
    replies = iter(['{"gold":7}', '{"gold":"birch"}', "{}"])
    evidence = {"blocks": ["birch"], "locator": "char 0", "valid_as_of": "2024-01-01"}
    results = check(
        {task.id: task},
        lambda _: evidence,
        lambda *_: next(replies),
        tmp_path,
        "before",
        lambda: datetime(2024, 1, 1, tzinfo=UTC),
    )
    assert results[0]["status"] == "unverified"
    (attempt,) = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert attempt["arm"] == "refresh" and attempt["vendor"] == "claude"


def test_github_tag_keeps_its_spelling_in_grader_memory_screen_and_refresh(tmp_path: Path) -> None:
    # Numeric tags identify separate Git refs. A PyPI version count is a quantity.
    github = make_task("B6", url="https://github.com/invented/repo", gold="1.10")
    pypi = make_task("B6", url="https://pypi.org/project/invented/", gold="12")
    for task, answer, outcome in [
        (github, "1.1", "WRONG"),
        (github, '"1.10".', "CORRECT"),
        (pypi, "12.0 versions.", "CORRECT"),
    ]:
        grades, queue = grade_runs(
            {task.id: task}, [run_record(task, answer=answer)], never_called, tmp_path
        )
        assert grades[0]["outcome"] == outcome and not queue

    evidence = {
        "question": "Which release?",
        "answer": "1.10",
        "blocks": ["tag=1.10"],
        "locator": "release window",
        "valid_as_of": "2024-01-01",
    }

    def models(vendor: str, prompt: str, runtime: Path) -> str:
        if prompt.startswith(MEMORY):
            return "1.1"
        if prompt.startswith(WRITER):
            return '{"question":"Which release?", "gold":"1.10"}'
        return '{"ok":true}'

    assert (
        prepare("B6", 1, github.url, evidence, random.Random(1), invoke=models, runtime=tmp_path)[
            "gold"
        ]
        == "1.10"
    )

    def fresh(_: Record) -> Record:
        return dict(evidence, answer="1.1")

    rows = check(
        {github.id: github},
        fresh,
        never_called,
        tmp_path,
        "before",
        lambda: datetime(2024, 1, 1, tzinfo=UTC),
    )
    assert rows[0]["status"] == "changed"
