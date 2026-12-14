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


def test_partial_compares_only_matched_tasks_and_reports_grounding_for_both_sides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    grades = tmp_path / "grades.jsonl"
    write_jsonl(
        grades,
        [
            grade("R1-01", "cc_default", "WRONG") | {"grounded": False},
            grade("R1-01", "cc_hearth3", "CORRECT") | {"grounded": True},
            grade("R1-02", "cc_default", "CORRECT") | {"grounded": True},
            grade("R1-02", "cc_hearth3", "NO ANSWER") | {"grounded": False},
            grade("R1-03", "cc_default", "CORRECT"),
            grade("R1-03", "cc_hearth3", "CORRECT"),
            grade("R1-04", "cc_default", "WRONG"),
            grade("R1-04", "cc_hearth3", "NO ANSWER"),
            grade("R1-05", "cc_hearth3", "CORRECT"),
            grade("R1-01", "cc_hearth3", "WRONG", 2),
            grade("R1-01", "cc_hearth_added", "WRONG"),
            grade("W3-01", "gk_default", "NO ANSWER"),
            grade("W3-01", "gk_hearth", "CORRECT"),
        ],
    )
    monkeypatch.setattr(sys, "argv", ["b3_analyze", "--partial", "--grades", str(grades)])
    b3_analyze.main()
    report = capsys.readouterr().out
    assert "A\tB\tn\tboth_correct\tonly_A\tonly_B\tboth_wrong" in report
    assert "cc_default\tcc_hearth3\t4\t1\t1\t1\t1" in report
    assert "cc_hearth3\tcc_hearth_added\t1\t0\t1\t0\t0" in report
    assert "R1-01\tcc_default\tcc_hearth3\tB\tfalse\ttrue" in report
    assert "R1-02\tcc_default\tcc_hearth3\tA\ttrue\tfalse" in report
    assert "W3-01\tgk_default\tgk_hearth\tB\tunknown\tunknown" in report
    assert "R1-05" not in report and "3/5" not in report
    assert "cc_default\tcc_default" not in report
    assert "R1\tcc_hearth3\tcc_default\t4\t2\t2\t1\t1" in report


def test_grades_alone_require_explicit_partial_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "grades"
    write_jsonl(path, [grade("R1-01", "cc_default", "CORRECT")])
    monkeypatch.setattr(sys, "argv", ["b3_analyze", "--grades", str(path)])
    with pytest.raises(SystemExit) as exc:
        b3_analyze.main()
    assert exc.value.code == 2
    assert "--partial" in capsys.readouterr().err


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
    assert [
        s.split()
        for s in lines
        if s.startswith("R8") and not s.startswith("R8-") and "\tcc_hearth3\t" in s
    ] == [
        ["R8", "cc_hearth3", "cc_default", "2", "1", "1", "1", "1"],
        ["R8/video-long", "cc_hearth3", "cc_default", "1", "1", "0", "1", "0"],
        ["R8/video-long-reserve", "cc_hearth3", "cc_default", "1", "0", "1", "0", "1"],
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


def test_grades_keep_read_evidence_even_when_the_budget_was_hit(tmp_path: Path) -> None:
    task = Task.model_construct(id="R1-01", row="R1", url="https://source.test/p")
    run = {
        "id": task.id,
        "row": task.row,
        "pass": 1,
        "valid": True,
        "answer": "",
        "call_failed": False,
        "budget_hit": True,
    }
    runs = [
        run | {"arm": "cc_default", "grounded": True, "grounded_tool": "Bash"},
        run | {"arm": "cc_hearth3", "grounded": False, "grounded_tool": None},
        run | {"arm": "cc_playwright", "grounded": True},
        run | {"arm": "cc_wigolo", "grounded": False},
        run | {"arm": "cx_default"},
    ]
    grades, _ = grade_runs({task.id: task}, runs, lambda *_: pytest.fail("model"), tmp_path)
    assert [(g["grounded"], g["grounded_tool"]) for g in grades] == [
        (True, "Bash"),
        (False, None),
        (None, None),
        (None, None),
        (None, None),
    ]
