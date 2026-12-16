"""Final failed observations must survive grading, publication and independent recount."""

import json
from pathlib import Path

import pytest
from evals.capability.analyze import analyze
from evals.capability.grade import bind_tasks, grade_runs
from evals.capability.tasks import Record, read_jsonl, read_tasks, write_jsonl
from evals.capability.tasks_progress import file_digest

from tests.unit.test_capability_analysis import invented_files
from tests.unit.test_capability_tasks import never_called


def test_tagged_no_answers_recount_from_public_grades(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    observations = read_jsonl(runs)
    decisions = read_jsonl(grades)
    public = [run | grade for run, grade in zip(observations, decisions, strict=True)]
    index = read_tasks(tasks)
    failures = {
        ("A1-01", "cc_hearth", 1): ("arm", "prompt too long"),
        ("A1-01", "cc_builtin", 2): ("invalid_exhausted", "claude rate limit"),
    }
    for i, run in enumerate(observations):
        key = run["id"], run["arm"], run["pass"]
        if key in failures:
            cause, tag = failures[key]
            run.update(call_failed=True, failure_cause=cause, failure_tag=tag)
            results, pending = grade_runs(index, [run], never_called, tmp_path)
            [public[i]] = results
            assert not pending
            assert (public[i]["outcome"], public[i]["failure_cause"], public[i]["failure_tag"]) == (
                "NO ANSWER",
                cause,
                tag,
            )
    write_jsonl(runs, observations)
    public = bind_tasks(public, tasks, file_digest(runs))
    write_jsonl(grades, public)
    for name, records in (("private", runs), ("public", grades)):
        analyze(
            tasks,
            records,
            grades,
            tmp_path / name,
            tmp_path / "pin.json",
            [tmp_path / "invalid-runs.jsonl"],
            fixture=True,
        )
    for artifact in ("summary.json", "report.md", "rows.json"):
        assert (tmp_path / "private" / artifact).read_bytes() == (
            tmp_path / "public" / artifact
        ).read_bytes()
    tables = json.loads((tmp_path / "public" / "summary.json").read_text(encoding="utf-8"))[
        "tables"
    ]
    assert tables["Pairs that exhausted INVALID retries"] == [
        {"id": "A1-01", "arm": "cc_builtin", "pass": 2, "last_reason": "claude rate limit"}
    ]
    assert {"arm": "cc_hearth", "tag": "prompt too long", "no_answers": 1} in tables[
        "NO ANSWER by arm and tag (all passes)"
    ]
    # Reject edits that would silently change a frozen terminal observation.
    for edits in (
        {"outcome": "WRONG"},
        {"failure_cause": None},
        {"failure_tag": "other"},
        {"call_failed": False},
        {"budget_hit": True},
    ):
        changed = [
            grade | edits if grade.get("failure_cause") == "arm" else grade for grade in public
        ]
        write_jsonl(grades, changed)
        with pytest.raises(ValueError, match="failed client"):
            analyze(
                tasks,
                runs,
                grades,
                tmp_path / "inconsistent",
                tmp_path / "pin.json",
                [tmp_path / "invalid-runs.jsonl"],
                fixture=True,
            )


def test_attempts_are_counted_by_origin_including_legacy_journals(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    journal = tmp_path / "invalid-runs.jsonl"
    base = {"task": "A1-01", "arm": "cc_hearth"}
    events: list[Record] = [
        {"step": "vendor", "reason": "claude rate limit", "origin": "runner", "cause": "vendor"},
        {"step": "client", "reason": "needs review", "origin": "runner", "cause": "unclassified"},
        {"step": "interrupted", "reason": "interrupted before result commit"},
        {"step": "grader", "check": "vendor", "reason": "gpt rate limit"},
        {"step": "adjudicator", "reason": "invalid JSON", "origin": "role", "cause": "harness"},
        {"arm": "writer", "step": "draft", "check": "login", "reason": "expired login"},
    ]
    write_jsonl(journal, [base | event for event in events])
    out = tmp_path / "accounting"
    analyze(tasks, runs, grades, out, tmp_path / "pin.json", [journal], fixture=True)
    tables = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"]
    usage = {r["arm"]: r for r in tables["Recorded usage across all passes"]}
    assert usage["cc_hearth"]["invalid_attempts"] == 3
    runner = tables["Runner INVALID attempts by arm and cause (all passes)"]
    assert {r["arm"]: (r["vendor"], r["harness"]) for r in runner}["cc_hearth"] == (1, 1)
    assert {r["arm"]: r["unclassified"] for r in runner}["cc_hearth"] == 1
    assert tables["Role INVALID attempts by role and cause"] == [
        {"role": "adjudicator", "cause": "harness", "invalid_attempts": 1},
        {"role": "grader", "cause": "vendor", "invalid_attempts": 1},
        {"role": "writer", "cause": "vendor", "invalid_attempts": 1},
    ]
    headings = (out / "report.md").read_text(encoding="utf-8")
    assert (
        headings.index("## Primary (")
        < headings.index("## Runner INVALID")
        < headings.index("## Secondary (")
    )
