"""The adjudicated final grades recount as both the runs and the grades, first pass only."""

import json
from pathlib import Path

from evals.capability.analyze import analyze
from evals.capability.analyze_data import schedule
from evals.capability.grade import adjudicate, bind_tasks, grade_runs
from evals.capability.grade_rules import code_hashes
from evals.capability.runner import exhausted
from evals.capability.runtime import failed_arm
from evals.capability.tasks import Record, Task, read_jsonl, write_jsonl
from evals.capability.tasks_progress import file_digest
from evals.capability.telemetry import unavailable_usage

from tests.unit.test_capability_analysis import invented_files, sample_tasks

CODE = "def invented():\n    return 'triangle'"


def measured(task: Task, arm: str, number: int, transcript: Path) -> Record:
    """Runner records in the shapes the runner saves, keyed by task, arm and pass."""
    usage = {
        "seconds": 2.0,
        "calls": [{"tool": "scrape", "status": "ok", "characters": 40, "seconds": 1.0}],
        "turns": 3,
        "total_tokens": 300,
        "model_usage": {},
        "retry_browser": False,
        "archived_copy": False,
        "cost_usd": 0.01,
    }
    answer = f"ANSWER:\n```py\n{CODE}\n```" if task.row == "B5" else "ANSWER: triangle"
    status: Record = {"valid": True, "call_failed": False, "budget_hit": False, "answer": answer}
    if (task.row, arm) == ("A1", "cx_hearth"):
        usage, status = {**unavailable_usage(), "seconds": 4.0}, failed_arm("hearth_mcp_start")
    elif (task.row, arm) == ("A2", "cc_shell"):
        usage, status = {}, exhausted("gpt rate limit")
    elif (task.row, arm) == ("B4", "cc_builtin"):
        status = {**status, "budget_hit": True, "answer": ""}
    elif (task.row, arm) == ("C2", "cc_builtin"):
        status = {**status, "answer": "ANSWER: The page exists and is about squares."}
    record = {"id": task.id, "row": task.row, "arm": arm, "pass": number}
    return {**usage, **status, **record, "transcript_path": str(transcript)}


def graders(vendor: str, prompt: str, runtime: Path) -> str:
    data = json.loads(prompt.splitlines()[-1])
    disputed = "squares" in data["answer"]
    grade = "INCORRECT" if disputed and vendor == "grok" else "CORRECT"
    return json.dumps({"grade": grade, "cause_correct": True if "cause" in data else None})


def test_final_grades_recount_as_runs_and_grades(tmp_path: Path) -> None:
    strict, lenient = code_hashes(CODE)
    tasks = [
        t.model_copy(update={"gold": strict, "lenient_hashes": (lenient,)}) if t.row == "B5" else t
        for t in sample_tasks(1, 1)
    ]
    by_id = {t.id: t for t in tasks}
    transcript = tmp_path / "private-transcript.jsonl"
    transcript.write_text('{"type":"result","result":"invented private text"}\n', encoding="utf-8")
    keys = sorted(schedule(tasks, "none", True))
    runs = [measured(by_id[i], arm, n, transcript) for i, arm, n in keys]
    pending, queue = grade_runs(by_id, runs, graders, tmp_path)
    assert len(queue) == 1 and "private" not in json.dumps(pending)
    decision = {
        "review_id": queue[0]["review_id"],
        "outcome": "WRONG",
        "reason": "The page is missing.",
        "cause_correct": False,
    }
    final_path, task_path = tmp_path / "final.jsonl", tmp_path / "verified.jsonl"
    write_jsonl(task_path, [t.model_dump(mode="json") for t in tasks])
    runs_path = tmp_path / "runs.jsonl"
    write_jsonl(runs_path, runs)
    bound = bind_tasks(pending, task_path, file_digest(runs_path))
    final = adjudicate(bound, [decision], by_model=True)
    write_jsonl(final_path, final)
    out, pin = tmp_path / "results", tmp_path / "pin.json"
    pin.write_text(
        json.dumps({"commit": "a" * 40, "codex_model": "m", "codex_effort": "low"}),
        encoding="utf-8",
    )
    write_jsonl(tmp_path / "invalid-runs.jsonl", [])
    # The README recount passes the one adjudicated file as both --runs and --grades.
    analyze(
        task_path, final_path, final_path, out, pin, [tmp_path / "invalid-runs.jsonl"], fixture=True
    )
    tables = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"]
    (exhausted_pair,) = tables["Pairs that exhausted INVALID retries"]
    assert exhausted_pair == {
        "id": "A2-01",
        "arm": "cc_shell",
        "pass": 1,
        "last_reason": "gpt rate limit",
    }
    no_answer = {(r["arm"], r["tag"]) for r in tables["NO ANSWER by arm and tag (all passes)"]}
    assert {
        ("cx_hearth", "hearth_mcp_start"),
        ("cc_builtin", "window or budget ran out"),
    } <= no_answer
    (model,) = tables["Blind model adjudications"]
    assert (model["id"], model["arm"], model["outcome"]) == ("C2-01", "cc_builtin", "WRONG")
    assert all("answer" not in row for row in read_jsonl(final_path) if row["row"] == "B5")


def test_primary_pairs_use_only_the_first_pass(tmp_path: Path) -> None:
    tasks, runs, grades = invented_files(tmp_path)
    records = read_jsonl(grades)
    for row in records:
        if row["id"].startswith("A") and row["arm"] == "cc_hearth" and row["pass"] > 1:
            row["outcome"] = "WRONG"
    write_jsonl(grades, records)
    out = tmp_path / "report"
    invalid = [tmp_path / "invalid-runs.jsonl"]
    analyze(tasks, runs, grades, out, tmp_path / "pin.json", invalid, fixture=True)
    tables = json.loads((out / "summary.json").read_text(encoding="utf-8"))["tables"]
    (primary,) = tables["Primary (left is hearth)"]
    assert (primary["both"], primary["left_only"], primary["right_only"]) == (2, 0, 0)
    repeats = {row["arm"]: row for row in tables["Block A core across three passes"]}
    assert (repeats["cc_hearth"]["pass_1"], repeats["cc_hearth"]["pass_2"]) == (2, 0)
