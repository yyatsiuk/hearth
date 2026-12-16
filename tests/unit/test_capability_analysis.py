"""Statistical boundaries and the run matrix use only invented tasks."""

import json
import sys
from datetime import date
from pathlib import Path

import pytest
from evals.capability.analyze import analyze, main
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
from evals.capability.tasks_progress import file_digest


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


TYPES = {"plain HTML": 90, "PDF": 10}


def test_primary_claim_requires_a_stable_direction_and_is_symmetric() -> None:
    lead = Pair(20, 15, 3, 62)
    loss = Pair(20, 3, 15, 62)
    assert "more with hearth" in primary_words(lead, (0, 4), page_types=TYPES)
    assert "level" in primary_words(lead, (4, -1), page_types=TYPES)
    assert "built-in tools answered more" in primary_words(loss, (-4, -2), page_types=TYPES)
    assert "Page types" not in primary_words(lead, (0, 4), page_types=TYPES)
    level = primary_words(Pair(20, 5, 4, 71), (0, 0), page_types=TYPES)
    assert level.endswith(
        "Page types among the 100 pages, which can carry several: PDF 10, plain HTML 90."
    )
    unstable_loss = primary_words(loss, (2, -2), page_types=TYPES)
    assert "built-in tools answered more (35, hearth 23)" in unstable_loss
    assert "level across passes" in unstable_loss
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
    for row in ("A1", "A2"):
        for arm in ("cx_hearth", "cx_builtin"):
            selected = {key[0] for key in cut if key[0].startswith(row) and key[1] == arm}
            assert selected == {f"{row}-{i:02d}" for i in range(1, 26)}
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
                "turns": 4,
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
    stamp = file_digest(task_path)
    write_jsonl(grade_path, [grade | {"tasks_sha256": stamp} for grade in grades])
    (tmp_path / "pin.json").write_text(
        json.dumps(
            {"commit": "a" * 40, "codex_model": "invented-model", "codex_effort": "invented-effort"}
        ),
        encoding="utf-8",
    )
    write_jsonl(tmp_path / "invalid-runs.jsonl", [])
    return task_path, run_path, grade_path


def test_frozen_matrix_recounts_costs_routes_charts_and_three_way_outcomes(tmp_path: Path) -> None:
    paths = invented_files(tmp_path)
    out = tmp_path / "invented"
    analyze(*paths, out, tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"], fixture=True)
    result = json.loads((out / "summary.json").read_text(encoding="utf-8"))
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
        svg = (out / f"capability-{theme}.svg").read_text(encoding="utf-8")
        assert "Invented fixture" in svg and "Wrong answers" in svg and "Claude Code" in svg
        assert "Random pages: 2/2, 2/2, 2/2, 2/2, 2/2." in svg
    with pytest.raises(ValueError, match="task counts"):
        analyze(*paths, out, tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"])
    records = read_jsonl(paths[2])
    write_jsonl(paths[2], records[:-1])
    with pytest.raises(ValueError, match="1 missing"):
        analyze(*paths, out, tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"], fixture=True)
    write_jsonl(paths[2], [*records, records[0]])
    with pytest.raises(ValueError, match="duplicate"):
        analyze(*paths, out, tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"], fixture=True)
    write_jsonl(paths[2], records)
    runs = read_jsonl(paths[1])
    write_jsonl(paths[1], [{**runs[0], "valid": False}, *runs[1:]])
    with pytest.raises(ValueError, match="invalid run"):
        analyze(*paths, out, tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"], fixture=True)


def test_cli_reads_pins_journals_and_publishes_paired_adjudication_sensitivity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    decisions = read_jsonl(grades)
    changed = next(
        row
        for row in decisions
        if row["id"] == "A2-01" and row["arm"] == "cc_hearth" and row["pass"] == 1
    )
    changed["model_decision"] = {
        "vendor": "claude",
        "model": "invented-judge",
        "reason": "Names the tree.",
        "outcome": "CORRECT",
    }
    write_jsonl(grades, decisions)
    journal = tmp_path / "invalid-runs.jsonl"
    write_jsonl(
        journal,
        [
            {"task": "A2-01", "arm": "cc_hearth", "step": "grader", "reason": "login", "attempt": i}
            for i in (1, 2)
        ],
    )
    empty = tmp_path / "pass-1-invalid.jsonl"
    write_jsonl(empty, [])
    out = tmp_path / "report"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "analyze",
            "--tasks",
            str(tasks),
            "--runs",
            str(runs),
            "--grades",
            str(grades),
            "--out",
            str(out),
            "--fixture",
            "--pin",
            str(tmp_path / "pin.json"),
            "--invalid-runs",
            str(empty),
            "--invalid-runs",
            str(journal),
        ],
    )
    main()
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["pin"]["commit"] == "a" * 40
    assert "invented-model, invented-effort" in (out / "capability-light.svg").read_text(
        encoding="utf-8"
    )
    tables = summary["tables"]
    ledger = {row["arm"]: row for row in tables["Recorded usage across all passes"]}
    assert (
        ledger["cc_hearth"]["invalid_attempts"] == 0
        and ledger["cx_hearth"]["invalid_attempts"] == 0
    )
    assert ledger["cc_hearth"]["mean_steps"] == 4 and ledger["cc_hearth"]["adjudications"] == 1
    sensitivity = tables["Primary sensitivity to adjudication (first pass, Block A)"]
    assert [(r["hearth_correct"], r["builtin_correct"]) for r in sensitivity] == [
        (2, 2),
        (1, 2),
        (2, 2),
        (1, 2),
    ]
    assert len(tables["Blind model adjudications"]) == 1


def test_reported_grader_agreement_counts_cause_disagreements(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    records = read_jsonl(grades)
    missing = next(r for r in records if r["id"] == "C2-01" and r["arm"] == "cc_hearth")
    missing["votes"] = [
        {"grade": "CORRECT", "cause_correct": True},
        {"grade": "CORRECT", "cause_correct": False},
    ]
    missing["model_decision"] = {
        "vendor": "claude",
        "model": "invented-judge",
        "reason": "Reports the missing page.",
        "outcome": "CORRECT",
    }
    write_jsonl(grades, records)
    out = tmp_path / "report"
    analyze(
        tasks,
        runs,
        grades,
        out,
        tmp_path / "pin.json",
        [tmp_path / "invalid-runs.jsonl"],
        fixture=True,
    )
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    (agreement,) = summary["tables"]["Grader agreement across all passes"]
    assert (agreement["model_pairs"], agreement["agreed"]) == (1, 0)


def test_human_adjudications_publish_their_reason(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    records = read_jsonl(grades)
    reviewed = next(r for r in records if r["id"] == "A1-01" and r["arm"] == "cc_hearth")
    reviewed["human_decision"] = {
        "outcome": "CORRECT",
        "reason": "The answer names the triangle.",
        "cause_correct": None,
    }
    write_jsonl(grades, records)
    out = tmp_path / "report"
    invalid = [tmp_path / "invalid-runs.jsonl"]
    analyze(tasks, runs, grades, out, tmp_path / "pin.json", invalid, fixture=True)
    tables = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"]
    (human,) = tables["Human adjudications"]
    assert human["reason"] == "The answer names the triangle."
    del reviewed["human_decision"]["reason"]
    write_jsonl(grades, records)
    with pytest.raises(ValueError, match="invalid Grade"):
        analyze(tasks, runs, grades, out, tmp_path / "pin.json", invalid, fixture=True)


def test_level_primary_result_gives_page_type_prevalence(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    out = tmp_path / "report"
    invalid = [tmp_path / "invalid-runs.jsonl"]
    analyze(tasks, runs, grades, out, tmp_path / "pin.json", invalid, fixture=True)
    primary = json.loads((out / "summary.json").read_text(encoding="utf-8"))["report_wording"][0]
    assert primary.startswith("On random pages the two were level (2 and 2 of 2, hearth first).")
    assert "plain HTML 2" in primary


def test_grades_from_another_task_file_are_refused(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    out, pin, invalid = (
        tmp_path / "report",
        tmp_path / "pin.json",
        [tmp_path / "invalid-runs.jsonl"],
    )
    rows = read_jsonl(tasks)
    write_jsonl(tasks, [rows[0] | {"question": "Which shape?"}, *rows[1:]])
    with pytest.raises(ValueError, match="different task file"):
        analyze(tasks, runs, grades, out, pin, invalid, fixture=True)
    unbound = [{k: v for k, v in row.items() if k != "tasks_sha256"} for row in read_jsonl(grades)]
    write_jsonl(grades, unbound)
    with pytest.raises(ValueError, match="invalid Grade"):
        analyze(tasks, runs, grades, out, pin, invalid, fixture=True)


def test_failed_heading_captures_are_counted_per_arm(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    records = read_jsonl(grades)
    for row in records:
        if row["id"] == "C1-01" and (row["arm"], row["pass"]) in {
            ("cc_hearth", 1),
            ("cx_builtin", 1),
        }:
            row["heading_capture"] = "failed"
    write_jsonl(grades, records)
    out = tmp_path / "report"
    invalid = [tmp_path / "invalid-runs.jsonl"]
    analyze(tasks, runs, grades, out, tmp_path / "pin.json", invalid, fixture=True)
    usage = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"][
        "Recorded usage across all passes"
    ]
    counts = {row["arm"]: row["failed_heading_captures"] for row in usage}
    assert counts == {
        "cc_hearth": 1,
        "cc_builtin": 0,
        "cc_shell": 0,
        "cx_hearth": 0,
        "cx_builtin": 1,
    }
    assert "failed_heading_captures" in (out / "report.md").read_text(encoding="utf-8")


def test_totals_can_leave_out_tasks_whose_gold_a_check_left_unverified(tmp_path: Path) -> None:
    paths = invented_files(tmp_path)
    tasks = read_jsonl(paths[0])
    b2 = [t["id"] for t in tasks if t["row"] == "B2"]
    other = next(t["id"] for t in tasks if t["row"] == "A1")
    ok, unverified = {"status": "valid"}, {"status": "unverified"}
    changes = tmp_path / "gold-changes.jsonl"
    write_jsonl(
        changes,
        [
            *({"id": i, "before": ok, "after": unverified} for i in b2),
            {"id": other, "before": {"status": "changed"}, "after": ok},
        ],
    )
    out = tmp_path / "out"
    pin, journal = tmp_path / "pin.json", [tmp_path / "invalid-runs.jsonl"]
    analyze(*paths, out, pin, journal, fixture=True, gold_changes=changes)
    rows = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"][
        "Totals after excluding flagged tasks"
    ]
    left = {r["arm"]: r for r in rows if r["excluding"] == "unconfirmed gold"}
    total = len(tasks)
    assert left["cc_builtin"]["flagged_tasks"] == len(b2)
    assert (left["cc_builtin"]["remaining_tasks"], left["cc_builtin"]["correct"]) == (
        total - len(b2),
        total - len(b2),
    )
    assert (left["cc_hearth"]["remaining_tasks"], left["cc_hearth"]["correct"]) == (
        total - len(b2),
        total - len(b2),
    )
    analyze(*paths, out, pin, journal, fixture=True)
    rows = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"][
        "Totals after excluding flagged tasks"
    ]
    assert not [r for r in rows if r["excluding"] == "unconfirmed gold"]
