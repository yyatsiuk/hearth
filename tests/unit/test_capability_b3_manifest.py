"""A finisher needs the entire schedule, including Grok and the later Claude repeat."""

import subprocess
import sys
from pathlib import Path

import pytest
from evals.capability import b3_analyze, b3_manifest
from evals.capability.tasks import Record, write_jsonl
from evals.capability.tasks_progress import file_digest

# Hand count for the first task of an open row, independent of the scheduler.
FIRST = (
    "cc_default",
    "cc_hearth3",
    "cc_hearth_added",
    "cc_hearth_public",
    "cc_wigolo",
    "cc_playwright",
    "cc_crawl4ai",
    "cx_default",
    "cx_hearth3",
    "gk_default",
    "gk_hearth",
    "cc_hearth_installed",
    "cc_tavily",
    "cc_pagesift",
)


def _runs() -> list[Record]:
    return [
        {"id": "R1-01", "row": "R1", "arm": arm, "pass": number, "valid": True}
        for number, arms in [(1, FIRST), (2, FIRST[:2])]
        for arm in arms
    ]


def _files(path: Path, runs: list[Record], grades: list[Record] | None) -> list[str]:
    write_jsonl(path / "tasks", [{"id": "R1-01", "row": "R1"}])
    write_jsonl(path / "runs", runs)
    args = ["--tasks", str(path / "tasks"), "--runs", str(path / "runs")]
    if grades is not None:
        stamp = file_digest(path / "runs")
        write_jsonl(path / "grades", [row | {"runs_sha256": stamp} for row in grades])
        args.extend(["--grades", str(path / "grades")])
    return args


def _manifest(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "evals.capability.b3_manifest", *args],
        capture_output=True,
        text=True,
        check=False,
        encoding="utf-8",
    )


def test_require_checks_exact_run_keys_before_grading(tmp_path: Path) -> None:
    runs = _runs()
    complete = _manifest([*_files(tmp_path, runs, None), "--require"])
    assert complete.returncode == 0, complete.stderr
    assert "missing grade" not in complete.stdout
    for bad, reason in [
        (runs[:-1], "missing run"),
        ([*runs, runs[0]], "duplicate run"),
        ([*runs, runs[0] | {"pass": 3}], "extra run"),
        ([*runs[:-1], runs[0]], "missing run"),
        ([*runs[:-1], runs[-1] | {"valid": False}], "invalid run"),
    ]:
        failed = _manifest([*_files(tmp_path, bad, None), "--require"])
        assert failed.returncode != 0 and reason in failed.stdout
    incomplete = _manifest([*_files(tmp_path, runs, []), "--require"])
    assert incomplete.returncode != 0 and "missing grade" in incomplete.stdout


def test_previously_scored_unknown_client_failures_are_invalid(tmp_path: Path) -> None:
    runs = _runs()
    grades = [run | {"outcome": "CORRECT"} for run in runs]
    runs[0].update(call_failed=True, failure_tag="unclassified", failure_cause="arm")
    failed = _manifest(_files(tmp_path, runs, grades))
    assert failed.returncode != 0
    assert "unclassified" in failed.stdout and "R1-01" in failed.stdout


def test_manifest_rejects_missing_stamps_and_replaced_runs_with_identical_keys(
    tmp_path: Path,
) -> None:
    runs = _runs()
    _files(tmp_path, runs, None)
    tasks, saved = tmp_path / "tasks", tmp_path / "runs"
    stamp = file_digest(saved)
    grades = [r | {"outcome": "CORRECT", "runs_sha256": stamp} for r in runs]
    assert not b3_manifest.check(tasks, saved, grades).problems
    missing = [*grades[:-1], runs[-1] | {"outcome": "CORRECT"}]
    assert len(b3_manifest.check(tasks, saved, missing).grades) == len(grades) - 1
    write_jsonl(saved, [*runs[:-1], runs[-1] | {"seconds": 12}])
    stale = b3_manifest.check(tasks, saved, grades)
    assert not stale.grades
    assert any("different runs file" in issue for issue in stale.problems)


def test_manifest_excludes_both_runs_sharing_a_transcript(tmp_path: Path) -> None:
    runs = _runs()
    for row in (runs[0], runs[-2]):
        row["transcript_path"] = "private/shared.jsonl"
    _files(tmp_path, runs, None)
    result = b3_manifest.check(tmp_path / "tasks", tmp_path / "runs", None)
    assert result.planned - result.runs == {("R1-01", "cc_default", n) for n in (1, 2)}
    assert "transcript" in result.report() and "private" not in result.report()


def test_manifest_counts_missing_grok_and_repeat_even_without_grades(tmp_path: Path) -> None:
    runs = _runs()
    missing = _manifest(_files(tmp_path, runs[:9] + runs[11:15], None))
    assert missing.returncode != 0
    assert "row\tR1\t16\t13\t0" in missing.stdout
    assert "arm\tgk_hearth\t1\t0\t0" in missing.stdout
    assert "missing run\tR1-01\tgk_hearth\t1" in missing.stdout
    assert "missing run\tR1-01\tcc_hearth3\t2" in missing.stdout
    assert "missing grade\tR1-01\tcc_default\t1" in missing.stdout
    assert _manifest(_files(tmp_path, runs, None)).returncode != 0

    grades = [r | {"outcome": "NO ANSWER"} for r in runs]
    complete = _manifest(_files(tmp_path, runs, grades))
    assert complete.returncode == 0, complete.stderr
    assert "row\tR1\t16\t16\t16" in complete.stdout
    assert "arm\tcc_hearth3\t2\t2\t2" in complete.stdout


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("missing", "missing grade"),
        ("missing_run", "missing run"),
        ("extra", "extra grade"),
        ("extra_run", "extra run"),
        ("duplicate", "duplicate grade"),
        ("duplicate_run", "duplicate run"),
        ("invalid_run", "invalid run"),
        ("pending", "pending"),
        ("bad_outcome", "outcome"),
        ("invalid", "invalid grade"),
        ("preview", "preview"),
    ],
)
def test_strict_analysis_refuses_incomplete_inputs_even_on_the_repeat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
    reason: str,
) -> None:
    runs = _runs()
    grades = [r | {"outcome": "CORRECT"} for r in runs]
    rows = runs if change.endswith("_run") else grades
    match change.removesuffix("_run"):
        case "missing":
            rows.pop()
        case "extra":
            rows.append(rows[-1] | {"arm": "gk_default"})
        case "duplicate":
            rows.append(rows[-1])
        case "invalid":
            rows[-1]["valid"] = False
        case "pending":
            rows[-1]["outcome"] = None
        case "bad_outcome":
            rows[-1]["outcome"] = "INVALID"
        case "preview":
            rows[-1]["preview_graders"] = ["claude"]
    args = _files(tmp_path, runs, grades)
    monkeypatch.setattr(sys, "argv", ["b3_analyze", *args])
    with pytest.raises(SystemExit) as exc:
        b3_analyze.main()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "incomplete" in captured.err and reason in captured.err and "R1-01" in captured.err


def test_partial_analysis_skips_orphans_and_pending_grades(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = _runs()
    grades = [r | {"outcome": "CORRECT"} for r in runs[:4]]
    grades[2]["outcome"] = None
    args = _files(tmp_path, runs[:3], grades)
    monkeypatch.setattr(sys, "argv", ["b3_analyze", *args, "--partial"])
    b3_analyze.main()
    report = capsys.readouterr().out
    assert "cc_default\tcc_hearth3\t1\t1\t0\t0\t0" in report
    assert "cc_hearth_added" not in report and "cc_wigolo" not in report


def test_complete_analysis_uses_pass_one_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs = _runs()
    grades = [r | {"outcome": "CORRECT" if r["pass"] == 1 else "WRONG"} for r in runs]
    monkeypatch.setattr(sys, "argv", ["b3_analyze", *_files(tmp_path, runs, grades)])
    b3_analyze.main()
    report = capsys.readouterr().out
    assert "cc_default\tcc_hearth3\t1\t1\t0\t0\t0" in report
    assert "cc_hearth3\tcc_wigolo\t1\t1\t0\t0\t0" in report


def test_require_expects_every_reader_arm_past_the_old_cuts(tmp_path: Path) -> None:
    # R1-16 was outside the readers' first 190 and cc_hearth_public's W1 and W2 (PROTOCOL-3,
    # "Reader arms on all 360", 2026-12-14).
    readers = (
        "cc_hearth_public",
        "cc_wigolo",
        "cc_playwright",
        "cc_crawl4ai",
        "cc_tavily",
        "cc_pagesift",
        "cc_hearth_installed",
    )
    late = [
        {"id": "R1-16", "row": "R1", "arm": arm, "pass": 1, "valid": True}
        for arm in ("cc_default", "cc_hearth3", "cc_hearth_added", *readers)
    ]
    write_jsonl(tmp_path / "tasks", [{"id": "R1-16", "row": "R1"}])
    args = ["--tasks", str(tmp_path / "tasks"), "--runs", str(tmp_path / "runs"), "--require"]
    write_jsonl(tmp_path / "runs", late)
    complete = _manifest(args)
    assert complete.returncode == 0, complete.stdout + complete.stderr
    for arm in readers:
        write_jsonl(tmp_path / "runs", [run for run in late if run["arm"] != arm])
        failed = _manifest(args)
        assert failed.returncode != 0 and "missing run" in failed.stdout and arm in failed.stdout
    write_jsonl(tmp_path / "runs", [*late, late[0] | {"arm": "gk_default"}])
    extra = _manifest(args)
    assert extra.returncode != 0 and "extra run" in extra.stdout
