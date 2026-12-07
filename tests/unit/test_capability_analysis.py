"""Statistical boundaries and the run matrix use only invented tasks."""

import json
from datetime import date
from pathlib import Path

import pytest
from evals.capability.analyze import analyze
from evals.capability.analyze_data import ROWS, schedule
from evals.capability.analyze_stats import (
    Pair,
    primary_words,
    row_words,
    shell_words,
    sign_test,
    wrong_words,
)
from evals.capability.tasks import Task, read_jsonl, write_jsonl


def test_paired_thresholds_and_readme_words() -> None:
    assert sign_test(0, 0) == 1
    assert sign_test(6, 0) == 0.03125
    assert sign_test(1, 8) == sign_test(8, 1) == 0.0390625
    assert "No difference" in row_words(Pair(both=2, left=7, right=1, neither=0))
    assert "hearth was ahead" in row_words(Pair(both=1, left=6, right=0, neither=3))
    assert "built-in tools were ahead" in row_words(Pair(both=1, left=1, right=8, neither=0))


def test_an_empty_pair_has_no_rate() -> None:
    assert Pair(both=0, left=0, right=0, neither=0).n == 0
    with pytest.raises(ValueError, match="empty"):
        row_words(Pair(both=0, left=0, right=0, neither=0))


def test_primary_claim_requires_a_stable_direction_and_is_symmetric() -> None:
    lead = Pair(20, 15, 3, 62)
    loss = Pair(20, 3, 15, 62)
    assert "more with hearth" in primary_words(lead, (0, 4))
    assert "level" in primary_words(lead, (4, -1))
    assert "built-in tools answered more" in primary_words(loss, (-4, -2))
    unstable_loss = primary_words(loss, (2, -2))
    assert "built-in tools answered more (35, hearth 23)" in unstable_loss
    assert "stability verdict is level" in unstable_loss
    assert "at most two" in row_words(Pair(2, 6, 0, 2))
    assert "shell answered more" in shell_words(loss)
    assert "about as well" in shell_words(Pair(80, 5, 3, 12))
    assert "fewer wrong" in wrong_words(loss)
    assert "fewer" not in wrong_words(lead)


def sample_tasks(n_a: int, n_other: int) -> list[Task]:
    tasks = []
    for row in ROWS:
        for i in range(1, 1 + (n_a if row.startswith("A") else n_other)):
            tasks.append(
                Task(
                    id=f"{row}-{i:02d}",
                    row=row,
                    url=f"https://invented.test/{row}/{i}",
                    question="Which symbol?",
                    gold="0" * 64 if row == "B5" else "triangle",
                    lenient_hashes=("1" * 64,) if row == "B5" else (),
                    locator="invented block",
                    valid_as_of=date(2000, 1, 1),
                    adapter=row == "B6",
                    page_types=("plain HTML",) if row.startswith("A") else (),
                    position=150000 if row == "B4" else None,
                )
            )
    return tasks


def test_prespecified_cut_and_repeat_schedule() -> None:
    tasks = sample_tasks(50, 10)
    full = schedule(tasks, "none", False)
    cut = schedule(tasks, "codex-50", False)
    assert len(full) == 1150
    assert len(cut) == 1050
    assert ("A1-25", "cc_hearth", 3) in full and ("A1-26", "cc_hearth", 3) not in full
    assert ("B1-01", "cc_hearth", 2) not in full
    assert ("A2-01", "cx_hearth", 1) not in cut
    assert ("A2-01", "cc_shell", 1) in cut
    assert len(schedule(sample_tasks(40, 10), "a-80", False)) == 990


def invented_files(tmp_path: Path) -> tuple[Path, Path, Path]:
    tasks = sample_tasks(1, 1)
    key_order = sorted(schedule(tasks, "none", True))
    grades, runs = [], []
    for task_id, arm, pass_number in key_order:
        row = task_id.split("-")[0]
        key = {"id": task_id, "arm": arm, "pass": pass_number}
        correct = row != "B2" or arm == "cc_builtin"
        outcome = "CORRECT" if correct else "WRONG"
        if row == "B2" and arm == "cc_shell":
            outcome = "NO ANSWER"
        grades.append({**key, "outcome": outcome})
        runs.append(
            {
                **key,
                "row": row,
                "answer": "triangle",
                "call_failed": False,
                "valid": True,
                "budget_hit": False,
                "seconds": 1.5,
                "total_tokens": 456,
                "retry_browser": row == "B1" and arm == "cc_hearth",
                "archived_copy": False,
                "calls": [{"characters": None if row == "B3" and arm == "cc_hearth" else 7}],
            }
        )
    task_path, run_path, grade_path = (
        tmp_path / name for name in ("tasks.jsonl", "runs.jsonl", "grades.jsonl")
    )
    write_jsonl(task_path, [t.model_dump(mode="json") for t in tasks])
    write_jsonl(run_path, runs)
    write_jsonl(grade_path, grades)
    return task_path, run_path, grade_path


def test_frozen_matrix_recounts_costs_routes_charts_and_three_way_outcomes(tmp_path: Path) -> None:
    paths = invented_files(tmp_path)
    out = tmp_path / "invented"
    analyze(*paths, out, "invented", fixture=True)
    result = json.loads((out / "summary.json").read_text())
    tables = result["tables"]
    assert result["fixture"]
    cost = next(
        r
        for r in tables["Cost on tasks both arms answered correctly"]
        if r["pair"] == "cc_hearth/cc_builtin"
        and r["arm"] == "cc_builtin"
        and r["metric"] == "context characters"
    )
    assert (cost["both_correct"], cost["measured"], cost["mean"]) == (10, 9, 7)
    adjusted = next(
        r
        for r in tables["Totals after excluding flagged tasks"]
        if r["arm"] == "cc_builtin" and r["excluding"] == "retry_browser"
    )
    assert (adjusted["remaining_tasks"], adjusted["correct"]) == (10, 10)
    for theme in ("light", "dark"):
        svg = (out / f"capability-{theme}.svg").read_text()
        assert "Invented fixture" in svg and "Wrong answers" in svg and "Claude Code" in svg
        assert "Random pages: 2/2, 2/2, 2/2, 2/2, 2/2." in svg
    with pytest.raises(ValueError, match="task counts"):
        analyze(*paths, out, "invented")
    records = read_jsonl(paths[2])
    write_jsonl(paths[2], records[:-1])
    with pytest.raises(ValueError, match="1 missing"):
        analyze(*paths, out, "invented", fixture=True)
    write_jsonl(paths[2], [*records, records[0]])
    with pytest.raises(ValueError, match="duplicate"):
        analyze(*paths, out, "invented", fixture=True)
    write_jsonl(paths[2], records)
    runs = read_jsonl(paths[1])
    write_jsonl(paths[1], [{**runs[0], "valid": False}, *runs[1:]])
    with pytest.raises(ValueError, match="invalid run"):
        analyze(*paths, out, "invented", fixture=True)
