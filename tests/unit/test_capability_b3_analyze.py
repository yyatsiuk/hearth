"""Benchmark 3 scores pair only first-pass answers on the same task and harness."""

import sys
from pathlib import Path

import pytest
from evals.capability import b3_analyze
from evals.capability.grade import grade_runs
from evals.capability.tasks import Record, Task, write_jsonl


def grade(task: str, arm: str, outcome: str, number: int = 1) -> Record:
    return {
        "id": task,
        "row": task.split("-", maxsplit=1)[0],
        "arm": arm,
        "outcome": outcome,
        "pass": number,
    }


def test_b3_scores_use_each_arms_own_denominator_and_only_matched_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    grades = tmp_path / "grades.jsonl"
    write_jsonl(
        grades,
        [
            grade("W3-01", "gk_default", "NO ANSWER"),
            grade("W3-01", "gk_hearth", "CORRECT"),
            grade("T1-01", "cc_playwright", "CORRECT"),
            grade("R1-01", "cc_default", "WRONG"),
            grade("R1-02", "cc_default", "CORRECT"),
            grade("R1-03", "cc_default", "CORRECT"),
            grade("R1-02", "cc_hearth3", "NO ANSWER"),
            grade("R1-01", "cc_hearth3", "CORRECT"),
            grade("R1-04", "cc_hearth3", "CORRECT"),
            grade("R1-03", "cc_hearth3", "CORRECT"),
            grade("R1-01", "cc_hearth_added", "CORRECT"),
            grade("R1-02", "cc_hearth_added", "CORRECT"),
            grade("R1-04", "cc_hearth_added", "WRONG"),
            grade("R1-01", "cx_default", "CORRECT"),
            grade("R1-01", "cx_hearth3", "WRONG"),
            grade("R1-01", "cc_hearth3", "WRONG", 2),
            grade("A1-01", "cc_default", "CORRECT"),
            grade("R1-05", "cc_builtin", "CORRECT"),
        ],
    )
    monkeypatch.setattr(sys, "argv", ["b3_analyze", "--grades", str(grades)])
    b3_analyze.main()
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        ["row", "arm", "correct/N", "default", "paired", "wins", "losses"],
        ["R1", "cc_default", "2/3", "cc_default", "3", "0", "0"],
        ["R1", "cc_hearth3", "3/4", "cc_default", "3", "1", "1"],
        ["R1", "cc_hearth_added", "2/3", "cc_default", "2", "1", "0"],
        ["R1", "cx_default", "1/1", "cx_default", "1", "0", "0"],
        ["R1", "cx_hearth3", "0/1", "cx_default", "1", "0", "1"],
        ["T1", "cc_playwright", "1/1", "cc_default", "0", "0", "0"],
        ["W3", "gk_default", "0/1", "gk_default", "1", "0", "0"],
        ["W3", "gk_hearth", "1/1", "gk_default", "1", "1", "0"],
    ]


def test_r8_scores_preserve_the_original_list_and_count_the_reserve_separately() -> None:
    draw = [
        {"row": "R8", "ordinal": 1, "pool": "video-long", "decision": "kept"},
        {"row": "R8", "ordinal": 2, "pool": "video-long", "decision": "rejected"},
        {"row": "R8", "ordinal": 2, "pool": "video-long-reserve", "decision": "kept"},
    ]
    grades = [
        grade("R8-01", "cc_default", "WRONG"),
        grade("R8-01", "cc_hearth3", "CORRECT"),
        grade("R8-02", "cc_default", "CORRECT"),
        grade("R8-02", "cc_hearth3", "WRONG"),
    ]
    lines = b3_analyze.analyze(grades, draw=draw).splitlines()
    assert [s.split() for s in lines if "\tcc_hearth3\t" in s] == [
        ["R8", "cc_hearth3", "1/2", "cc_default", "2", "1", "1"],
        ["R8/video-long", "cc_hearth3", "1/1", "cc_default", "1", "1", "0"],
        ["R8/video-long-reserve", "cc_hearth3", "0/1", "cc_default", "1", "0", "1"],
    ]
    with pytest.raises(ValueError, match="R8"):
        b3_analyze.analyze(grades, draw=draw[:-1])


def test_analyzer_does_not_score_duplicates_or_pending_decisions() -> None:
    item = grade("R8-01", "cc_default", "CORRECT")
    with pytest.raises(ValueError, match="duplicate"):
        b3_analyze.analyze([item, item])
    with pytest.raises(ValueError, match="outcome"):
        b3_analyze.analyze([item | {"outcome": None}])


def test_crawl4ai_flag_survives_script_grading_for_the_filtered_recount(tmp_path: Path) -> None:
    task = Task.model_validate(
        {
            "id": "R4-01",
            "row": "R4",
            "url": "https://data.example/sheet.csv",
            "question": "What is the count?",
            "gold": "12",
            "locator": "row 6001",
            "valid_as_of": "2030-01-01",
        }
    )
    run = {
        "id": task.id,
        "row": task.row,
        "arm": "cc_crawl4ai",
        "pass": 1,
        "valid": True,
        "answer": "ANSWER: 12",
        "call_failed": False,
        "budget_hit": False,
        "crawl4ai_stealth": True,
    }
    grades, queue = grade_runs({task.id: task}, [run], lambda *_: pytest.fail("model"), tmp_path)
    assert not queue and grades[0]["crawl4ai_stealth"] is True
    assert "cc_crawl4ai" in b3_analyze.analyze(grades)
    assert "cc_crawl4ai" not in b3_analyze.analyze(grades, exclude_flagged=True)
