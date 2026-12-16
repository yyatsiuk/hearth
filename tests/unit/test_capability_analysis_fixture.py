"""The offline fixture exercises all rows through the same public CLI implementation."""

import hashlib
import json
from pathlib import Path

import pytest
from evals.capability.analyze import analyze
from evals.capability.fixture import CODE, exercise
from evals.capability.tasks import read_jsonl, write_jsonl


def test_invented_pipeline_can_be_recounted_without_private_code(tmp_path: Path) -> None:
    folder = tmp_path / "fixture"
    summary = exercise(folder)
    assert summary["tasks"] == 12 and summary["runs"] == 72
    assert summary["simulated_model_calls"]["claude memory"] == 22
    assert summary["changed_gold"] == summary["simulated_adjudications"] == 1
    assert any(
        row["reason"] == "plain HTML contains browser text"
        for row in read_jsonl(folder / "draw.jsonl")
    )
    source_rejections = {
        r["reason"] for r in read_jsonl(folder / "draw.jsonl") if r["decision"] == "rejected"
    }
    assert "overlap" in source_rejections
    # The parser counts secondary WebFetch usage and leaves unavailable hosted bytes unknown.
    runs = read_jsonl(folder / "invented-runs.jsonl")
    built_in = next(r for r in runs if r["arm"] == "cc_builtin")
    assert built_in["total_tokens"] == 170 and built_in["calls"][0]["seconds"] == 1.0
    codex = next(r for r in runs if r["arm"] == "cx_builtin")
    assert codex["calls"][0]["characters"] is None and codex["calls"][0]["seconds"] == 1.0
    published = folder / "grades.jsonl"
    grades = read_jsonl(published)
    assert {r["outcome"] for r in grades} == {"CORRECT", "WRONG", "NO ANSWER"}
    code_grades = [r for r in grades if r["row"] == "B5"]
    assert len(code_grades) == 5
    assert all(
        "answer" not in r
        and r["answer_hashes"]["strict"] == hashlib.sha256(CODE.encode()).hexdigest()
        for r in code_grades
    )
    recount = folder / "public-recount"
    analyze(
        folder / "verified.jsonl",
        published,
        published,
        recount,
        folder / "pin.json",
        [folder / "invalid-runs.jsonl"],
        fixture=True,
    )
    for name in (
        "rows.json",
        "summary.json",
        "report.md",
        "readme-section.md",
        "capability-dark.svg",
        "capability-light.svg",
    ):
        assert (recount / name).read_bytes() == (folder / "analysis" / name).read_bytes()
    assert json.loads((recount / "summary.json").read_text(encoding="utf-8"))["fixture"] is True
    with pytest.raises(ValueError, match="new or empty"):
        exercise(folder)


def test_publication_method_and_model_adjudication_disclosure(tmp_path: Path) -> None:
    folder = tmp_path / "fixture"
    exercise(folder)
    file = folder / "grades.jsonl"
    grades = read_jsonl(file)
    reviewed = next(g for g in grades if "human_decision" in g)
    decision = reviewed.pop("human_decision")
    reviewed["model_decision"] = {**decision, "vendor": "invented", "model": "invented-judge"}
    write_jsonl(file, grades)
    target = folder / "model-review"
    analyze(
        folder / "verified.jsonl",
        file,
        file,
        target,
        folder / "pin.json",
        [folder / "invalid-runs.jsonl"],
        fixture=True,
    )
    summary = json.loads((target / "summary.json").read_text(encoding="utf-8"))
    method = summary["readme_method"]
    assert "3 randomly drawn pages and 9 capability and control tasks" in method
    snippet = (target / "readme-section.md").read_text(encoding="utf-8")
    assert method in snippet and "<picture>" in snippet
    assert "Find the official page" in snippet and "Missing page reported" in snippet
    assert all(sentence not in snippet for sentence in summary["report_wording"])
    tables = summary["tables"]
    assert tables["Grader agreement across all passes"][0]["model_decisions"] == 1
    assert not tables["Human adjudications"]
    assert tables["Blind model adjudications"][0]["model"] == "invented-judge"
