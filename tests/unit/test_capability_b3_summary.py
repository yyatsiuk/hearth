"""Benchmark 3 summary statistics on small synthetic grades."""

import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from evals.capability import (
    b3_chart,
    b3_context,
    b3_latest,
    b3_names,
    b3_readme,
    b3_report,
    b3_row_cost,
    b3_summary,
    b3_tables,
    b3_words,
)
from evals.capability.b3_summary import Grade


def _grade(
    task: str, arm: str, correct: bool, *, row: str = "R1", run_pass: int = 1, cost: float = 1.0
) -> Grade:
    outcome = "CORRECT" if correct else "NO ANSWER"
    return Grade(task, row, arm, run_pass, outcome, cost, cost, cost, False, context_tokens=cost)


def _full(arm: str, correct: set[str], *, run_pass: int = 1) -> list[Grade]:
    """Every task of the frozen layout, correct where named."""
    return [
        _grade(f"{row}-{i:02d}", arm, f"{row}-{i:02d}" in correct, row=row, run_pass=run_pass)
        for row, size in b3_summary.ROW_TASKS.items()
        for i in range(1, size + 1)
    ]


def test_wilson_matches_published_values() -> None:
    assert b3_summary.wilson(5, 10) == pytest.approx((0.2366, 0.7634), abs=5e-5)
    assert b3_summary.wilson(0, 10) == pytest.approx((0.0, 0.2775), abs=5e-5)
    with pytest.raises(ValueError):
        b3_summary.wilson(0, 0)


def test_values_are_rounded_once_when_rendered() -> None:
    low, _ = b3_summary.wilson(281, 360)  # 0.734964...: stored at 4 places it printed as 74%
    assert f"{low:.0%}" == "73%"
    left = {"t0": _grade("t0", "a", True, cost=0.049462)}  # stored as 0.0495, printed $0.050
    right = {"t0": _grade("t0", "b", True)}
    medians = b3_summary.matched_medians(left, right)
    assert b3_words.money(medians["cost_usd"]["left"]) == "$0.049"


def _jsonl(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def test_a_grade_counts_only_while_its_run_is_live(tmp_path: Path) -> None:
    run = {
        "id": "R1-01",
        "row": "R1",
        "arm": "cc_wigolo",
        "pass": 1,
        "valid": True,
        "outcome": "CORRECT",
        "seconds": 12.5,
        "cost_usd": 0.02,
        "calls": [],
    }
    rerun = {**run, "id": "R1-02", "seconds": 30.0}
    quarantined = {**run, "id": "R1-03"}
    _jsonl(tmp_path / "grades" / "R1" / "final.jsonl", [run, rerun, quarantined])
    # R1-02 was re-run (its live run has other seconds); R1-03's run was moved out.
    _jsonl(tmp_path / "lanes" / "batch-R1" / "runs.jsonl", [run, {**rerun, "seconds": 31.0}])
    assert [g.id for g in b3_summary.load_grades(tmp_path)] == ["R1-01"]


def test_paired_counts_and_exact_sign_test() -> None:
    left = {f"t{i}": _grade(f"t{i}", "a", i < 9) for i in range(10)}
    right = {f"t{i}": _grade(f"t{i}", "b", i in {0, 9}) for i in range(10)}
    pair = b3_summary.paired(left, right)
    assert (pair["both"], pair["left_only"], pair["right_only"], pair["neither"]) == (1, 8, 1, 0)
    assert pair["p"] == pytest.approx(20 / 512)
    assert b3_summary.paired(left, left)["p"] == 1.0
    assert pair["right_when_left_only"] == {"WRONG": 0, "NO ANSWER": 8}


def test_a_smaller_harness_pair_is_partial() -> None:
    grades = [_grade(f"R1-{i:02d}", "gk_hearth", True) for i in range(1, 11)]
    grades += [_grade(f"R1-{i:02d}", "gk_default", i < 4) for i in range(1, 11)]
    other = b3_summary.summarise(grades, {}, flags=set())["other_harnesses"]
    assert other["grok"]["status"] == "partial"
    assert (other["grok"]["n"], other["grok"]["left_only"]) == (10, 7)
    assert other["codex"] == {"status": "not measured yet"}


def test_matched_medians_use_only_questions_both_got_right() -> None:
    left = {
        "x": _grade("x", "a", True, cost=1),
        "y": _grade("y", "a", True, cost=9),
        "z": _grade("z", "a", False, cost=50),
    }
    right = {
        "x": _grade("x", "b", True, cost=3),
        "y": _grade("y", "b", False, cost=7),
        "z": _grade("z", "b", True, cost=5),
    }
    medians = b3_summary.matched_medians(left, right)
    assert medians["both_correct"] == 1
    assert medians["cost_usd"] == {"matched": 1, "left": 1.0, "right": 3.0}


def test_an_arm_needs_every_task_and_no_invalid_flag() -> None:
    grades = _full("cc_default", {"R1-01"}) + _full("cc_hearth3", {"R1-01", "R1-02"})
    grades += _full("cc_wigolo", set())[:-1]
    summary = b3_summary.summarise(grades, {}, flags={"cc_hearth3"})
    status = {arm: v["status"] for arm, v in summary["arms"].items()}
    assert status["cc_default"] == "measured"
    assert status["cc_hearth3"] == "not measured yet"  # flagged
    assert status["cc_wigolo"] == "not measured yet"  # 359 of 360
    assert "correct" not in summary["arms"]["cc_wigolo"]


def test_playwright_halves_count_as_one_arm() -> None:
    record = {
        "id": "W1-01",
        "row": "W1",
        "arm": "cc_playwright_ext",
        "pass": 1,
        "valid": True,
        "outcome": "WRONG",
        "answer": "text that must not survive",
        "calls": [],
    }
    kept = b3_summary.grade(record)
    assert kept is not None and kept.arm == "cc_playwright"
    assert "text that must not survive" not in repr(kept)
    assert b3_summary.grade({**record, "valid": False}) is None


def test_denied_runs_leave_the_pair_and_the_repeat_is_counted() -> None:
    grades = _full("cc_default", {"R1-01"}) + _full("cc_hearth3", {"R1-01", "R1-02", "R1-03"})
    grades += [
        _grade("R1-01", "cc_default", False, run_pass=2),
        _grade("R1-01", "cc_hearth3", True, run_pass=2),
    ]
    summary = b3_summary.summarise(grades, {"R1-02": Counter({"Bash": 2})}, flags=set())
    denials = summary["permission_denials"]
    assert denials["runs"] == 1 and denials["by_tool"] == {"Bash": 2}
    without = denials["without_those_runs"][0]
    assert (without["n"], without["left_only"], without["right_only"]) == (359, 1, 0)
    assert summary["repeat"]["second_pass"]["left_only"] == 1
    assert summary["repeat"]["first_pass_same_tasks"]["n"] == 1


def test_written_numbers_keep_eight_significant_digits() -> None:
    value = {"a": [0.029297049999999998, 3], "p": 1.3280368233066497e-11, "n": None, "ok": True}
    assert b3_summary.rounded(value) == {
        "a": [0.02929705, 3],
        "p": 1.3280368e-11,
        "n": None,
        "ok": True,
    }
    digits = re.findall(r"\d{15,}", b3_report.SUMMARY.read_text(encoding="utf-8"))
    assert digits == []


def test_committed_summary_matches_readme_and_charts() -> None:
    summary = json.loads(b3_report.SUMMARY.read_text(encoding="utf-8"))
    latest = json.loads(b3_latest.LATEST.read_text(encoding="utf-8"))
    earlier = json.loads(b3_latest.EARLIER.read_text(encoding="utf-8"))
    for path, content in b3_report.outputs(summary, latest, earlier).items():
        assert Path(path).read_text(encoding="utf-8") == content, f"rerun b3_report for {path}"


def test_a_measured_rival_gets_its_line_table_columns_and_bar() -> None:
    grades = _full("cc_default", {"R1-01"}) + _full("cc_hearth3", {"R1-01", "W1-01", "W1-02"})
    grades += _full("cc_hearth_added", {"R1-01", "R1-02"}) + _full("cc_playwright", {"W1-01"})
    grades += _full("cc_hearth_public", {"R1-01", "W1-01", "W1-02"})
    summary = b3_summary.summarise(grades, {}, flags=set())
    details = b3_tables.results_block(summary)
    assert "**Playwright MCP: 1 of 360, hearth only, Chrome on 3**" in details
    assert "Playwright MCP;" not in details  # not listed as unmeasured
    assert "hearth only, Chrome on against Playwright MCP" in details
    readme = b3_readme.readme_block(summary, LATER)
    assert (
        "**As Claude Code's only web tool, hearth held its own:** it got 3 of 360 right,"
        " against 1 for a similar tool (Playwright MCP 1). On this benchmark it showed no"
        " measurable difference from Playwright MCP." in readme
    )
    assert "Playwright MCP: 1 of 360 correct" in b3_chart.headline(summary, b3_chart.THEMES["dark"])


def test_no_dagger_in_the_readme_or_charts_and_one_plain_sentence_in_benchmarks() -> None:
    arms = list(b3_summary.CLAUDE_ARMS)
    grades = [
        g
        for i, arm in enumerate(arms)
        for g in _full(arm, {f"R1-{j:02d}" for j in range(1, i + 2)})
    ]
    summary = b3_summary.summarise(grades, {}, flags=set())
    assert all(v["status"] == "measured" for v in summary["arms"].values())
    shown = {"readme": b3_readme.readme_block(summary, LATER)}
    for mode, theme in b3_chart.THEMES.items():
        shown[f"chart-{mode}"] = b3_chart.headline(summary, theme)
        shown[f"groups-{mode}"] = b3_chart.by_row(summary, theme, "cc_default", "cc_hearth_added")
    for where, text in shown.items():
        assert "\u2020" not in text, f"a dagger in {where}"
    benchmarks = b3_tables.results_block(summary)
    # The protocol's history, as PROTOCOL-3 and its git log record it (2026-12-10 to 12-14).
    for fact in (
        "Planned before the questions were drawn (the protocol was committed on 2026-12-10):",
        "Claude Code alone against Claude Code + hearth (Chrome on), on all 360 questions",
        "hearth with Chrome off on 90 questions, and Playwright MCP, Wigolo and Crawl4AI on 190",
        "On 2026-12-12, during the draw and before any valid run of a reader setup",
        "After the first results were seen, the reader setups were extended to all 360",
        "and Tavily and PageSift were added",
    ):
        assert fact in benchmarks, fact


def test_crawl4ai_is_also_given_without_the_runs_where_stealth_was_on(tmp_path: Path) -> None:
    run = {
        "id": "R1-01",
        "row": "R1",
        "arm": "cc_crawl4ai",
        "pass": 1,
        "valid": True,
        "outcome": "CORRECT",
        "seconds": 9.0,
        "cost_usd": 0.01,
        "calls": [],
    }
    _jsonl(tmp_path / "grades" / "R1" / "final.jsonl", [run])
    _jsonl(tmp_path / "lanes" / "batch-R1" / "runs.jsonl", [{**run, "crawl4ai_stealth": True}])
    assert b3_summary.load_grades(tmp_path)[0].stealth

    arms = ("cc_default", "cc_hearth_added", "cc_hearth3", "cc_crawl4ai")
    grades = [g for arm in arms for g in _full(arm, {"R1-01", "R1-02", "R1-03"})]
    plain = b3_summary.summarise(grades, {}, flags=set())
    assert plain["arms"]["cc_crawl4ai"]["stealth"]["flagged"] == 0
    assert "per-call stealth" not in b3_tables.results_block(plain)

    stealthy = {"R1-01", "R1-05"}  # one correct, one not
    grades = [replace(g, stealth=g.id in stealthy) if g.arm == "cc_crawl4ai" else g for g in grades]
    summary = b3_summary.summarise(grades, {}, flags=set())
    sentence = (
        "In 2 of its 360 runs the agent switched on Crawl4AI's per-call stealth option;"
        " without those runs it answered 2 of 358."
    )
    assert sentence in b3_tables.results_block(summary)
    assert "stealth" not in b3_readme.readme_block(summary, LATER)  # the short README links to it
    assert summary["arms"]["cc_crawl4ai"]["stealth"]["without_flagged"]["wilson95"]


def test_hearth_as_installed_gets_its_own_marked_finding_when_ahead() -> None:
    ahead = {f"R1-{i:02d}" for i in range(1, 11)}
    grades = _full("cc_default", set()) + _full("cc_hearth_added", ahead)
    grades += _full("cc_hearth3", ahead)
    summary = b3_summary.summarise(grades, {}, flags=set())
    assert b3_words.installed_finding(summary) == ""  # not measured: no line
    grades += _full("cc_hearth_installed", ahead)
    readme = b3_tables.results_block(b3_summary.summarise(grades, {}, flags=set()))
    assert (
        "**Claude Code + hearth, with hearth's default settings (Chrome off), also helped: 0 to 10"
        " of 360**" in readme
    )
    assert "only Claude Code alone on 0, p = 0.002" in readme
    assert "This setup was added after the first results were seen." in readme


def test_the_shop_and_refusing_group_is_not_called_pages_that_refused() -> None:
    assert "refused the agent" not in b3_names.GROUPS["refused"]
    grades = _full("cc_default", set()) + _full("cc_hearth3", {"W1-01"})
    grades += _full("cc_wigolo", set())
    readme = b3_tables.results_block(b3_summary.summarise(grades, {}, flags=set()))
    assert "On shop pages and pages that refuse automated readers: 0 against 1 of 90." in readme
    assert "refused the agent" not in readme


def test_rival_prediction_columns_compare_hearth_only_with_the_rival() -> None:
    # Wigolo matches Claude Code alone on every task but is far behind hearth only.
    hearth = {f"R1-{i:02d}" for i in range(1, 31)}
    grades = _full("cc_default", set()) + _full("cc_hearth_added", set())
    grades += _full("cc_hearth3", hearth) + _full("cc_wigolo", set())
    table = "\n".join(b3_tables.predictions_table(b3_summary.summarise(grades, {}, flags=set())))
    header = table.splitlines()[0]
    assert "hearth only, Chrome on against alone" not in header  # never pre-registered
    rows = table.splitlines()
    js = next(line for line in rows if line.startswith("| Pages that need JavaScript"))
    wigolo_cell = js.split("|")[3]
    assert "(30 and 0 of 30" in wigolo_cell  # hearth only 30, Wigolo 0; not Wigolo 0 vs alone 0
    assert "of 24 row predictions held." in table  # two columns measured here


LATER: dict[str, Any] = {
    "date": "2027-01-05",
    "hearth": "9.9.9",
    "build": "a build made for this test",
    "model": "Claude Sonnet 9",
    "claude_code": "9.0.0",
    "tasks": 360,
    **{
        name: {
            "correct": correct,
            "wrong": 10,
            "no_answer": 360 - correct - 10,
            "median_seconds": seconds,
            "median_cost_usd": cost,
            "total_cost_usd": 360 * cost,
            "runs_without_cost": 0,
            "correct_14_december_claude_only": before,
        }
        for name, correct, seconds, cost, before in (
            ("alone", 200, 20.0, 0.05, 201),
            ("with", 230, 12.0, 0.03, 229),
        )
    },
    "paired": {"only_with": 40, "only_alone": 10, "p": 0.0},
    "hearth_only": {
        "correct": 222,
        "correct_14_december_code": 220,
        "correct_14_december_claude_only": 221,
        "only_new": 6,
        "only_old": 4,
        "p": 0.75,
    },
}


def _every_setup(gain: set[str], *, alone_cost: float = 1.0) -> dict[str, Any]:
    arms = [a for a in b3_summary.CLAUDE_ARMS if a != "cc_default"]
    grades = [g for arm in arms for g in _full(arm, gain)]
    alone = [replace(g, cost_usd=alone_cost) for g in _full("cc_default", set())]
    return b3_summary.summarise([*alone, *grades], {}, flags=set())


def test_the_readme_block_explains_the_setups_kinds_and_findings_without_p_values() -> None:
    gain = {f"R8-{i:02d}" for i in range(1, 21)}
    readme = b3_readme.readme_block(_every_setup(gain), LATER)
    assert len(readme.splitlines()) <= 45, "the README block must stay short"
    assert "| Kind of question | Questions |" in readme
    assert "**How to read it.**" in readme
    assert "Chrome on" not in readme  # the summary shows defaults only
    assert "**As Claude Code's only web tool, hearth held its own:** it got 20 of 360" in readme
    assert (
        "it showed no measurable difference from Playwright MCP, Wigolo, Crawl4AI, Tavily and"
        " PageSift." in readme
    )
    assert "compete" not in readme  # shown beside the similar tools, not as a contest
    assert "hearth (Chrome on)" not in readme  # no Chrome profile as the only web tool
    assert "p =" not in readme and "p <" not in readme  # p-values stay in BENCHMARKS
    assert "as installed" not in readme
    assert "docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14" in readme


def test_the_readme_leads_with_the_later_comparison_and_keeps_the_older_one_out() -> None:
    gain = {f"R8-{i:02d}" for i in range(1, 21)}
    readme = b3_readme.readme_block(_every_setup(gain), LATER)
    assert readme.startswith("**5 January 2027, hearth 9.9.9.**")
    assert "230 right instead of 200" in readme and "(the median)" in readme
    assert "instead of 20.0 s and $0.050." in readme
    assert "| Correct of 360 | 200 | 230 |" in readme
    assert "| Typical time per question | 20.0 s | 12.0 s |" in readme
    assert readme.index("| Correct of 360") < readme.index("### One web tool only")
    assert "hearth 9.9.9 is a build made for this test." in readme
    assert "All of them ran on 14 December" in readme
    assert "222" not in readme and "run again" not in readme  # earlier runs stay on the method page
    assert "Adding hearth" not in readme and "largest gains" not in readme  # 14 December history


def test_the_method_page_gives_the_judge_the_check_and_the_older_result() -> None:
    gain = {f"R8-{i:02d}" for i in range(1, 21)}
    summary = _every_setup(gain)
    history = [b3_readme.own_tools_bullet(summary), b3_readme.gains_bullet(summary)]
    earlier = {**LATER, "date": "2027-01-04", "hearth": "8.8.8"}
    page = b3_latest.benchmarks_block(LATER, earlier, history)
    for words in ("5 January 2027", "Claude alone", "Grok", "201 and 229", "0 \u2192 20"):
        assert words in page
    assert page.index("hearth 9.9.9") < page.index("on 4 January 2027, hearth 8.8.8")
    assert "Rule changed after the results" in page


def test_cheaper_is_said_only_when_the_mean_costs_are_lower() -> None:
    gain = {f"R8-{i:02d}" for i in range(1, 21)}
    assert "right more often and cheaper to run:" in b3_readme.own_tools_bullet(
        _every_setup(gain, alone_cost=2.0)
    )
    dearer = b3_readme.own_tools_bullet(_every_setup(gain, alone_cost=0.5))
    assert "cheaper" not in dearer and "right more often, but dearer to run:" in dearer
    level = b3_readme.own_tools_bullet(_every_setup(gain))
    assert "cheaper" not in level and "dearer" not in level
    assert "and $360.00 instead of $360.00 for all 360 questions" in level


def test_the_kinds_table_covers_every_row_once_and_sums_to_360() -> None:
    rows = [r for _, kind in b3_names.KINDS for r in kind]
    assert sorted(rows) == sorted(b3_summary.ROW_TASKS) and len(rows) == len(set(rows))
    summary = _every_setup(set())
    table = b3_readme.kinds_table(summary)[2:]
    assert sum(int(line.rstrip(" |").rsplit("|", 1)[1]) for line in table) == 360
    assert summary["tasks"] == 360


def test_per_question_medians_cover_every_run_and_count_runs_without_tokens() -> None:
    grades = _full("cc_playwright", {"R1-01"})
    grades = [replace(grades[0], total_tokens=None, cost_usd=None), *grades[1:]]
    grades = [*grades[:-1], replace(grades[-1], cost_usd=360.0)]  # one expensive question
    stats = b3_summary.per_question({g.id: g for g in grades})
    assert stats["runs"] == 360
    assert stats["total_tokens_missing"] == 1 and stats["cost_usd_missing"] == 1
    assert stats["seconds_missing"] == 0 and stats["context_tokens_missing"] == 0
    assert stats["total_tokens"] == 1.0 and stats["cost_usd"] == 1.0  # medians
    assert stats["cost_usd_total"] == 358.0 + 360.0
    assert stats["cost_usd_mean"] == pytest.approx(718.0 / 359)  # the mean counts it


def test_every_headline_chart_row_carries_its_time_context_and_median_cost_line() -> None:
    summary = _every_setup({"R1-01"})
    # One expensive question moves the mean, not the median shown under the bar.
    arm = summary["arms"]["cc_hearth3"]["per_question"]
    assert arm["cost_usd"] == 1.0
    assert "$1.000 per question" in b3_words.per_question_text({**arm, "cost_usd_mean": 9.0})
    chart = b3_chart.headline(summary, b3_chart.THEMES["light"])
    measured = [a for a, v in summary["arms"].items() if v["status"] == "measured"]
    assert len(measured) == 10
    lines = re.findall(r">([^<]* per question)</text>", chart)
    # One web tool only: not Claude Code with its own tools, and no Chrome-on setup.
    assert len(lines) == len(measured) - 4
    assert "Chrome on" not in chart and "14 December 2026" in chart
    line = r"\d+ s · \d+k tokens in context · \$\d\.\d{3} per question"
    assert all(re.fullmatch(line, x) for x in lines)
    assert "Claude Code with its own web tools" not in chart and "One web tool only" in chart


def test_context_is_the_input_of_the_last_main_model_request(tmp_path: Path) -> None:
    def event(message_id: str, model: str, new: int, read: int, written: int) -> dict[str, Any]:
        usage = {
            "input_tokens": new,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": written,
            "output_tokens": 999,  # output is not context
        }
        return {"type": "assistant", "message": {"id": message_id, "model": model, "usage": usage}}

    record = {"id": "R1-01", "row": "R1", "arm": "cc_playwright", "pass": 1}
    path = b3_context.transcript_path(tmp_path, record)
    assert path.name == "R1-01-cc_playwright.jsonl"
    events = [
        event("m1", "claude-sonnet-5-5", 5, 100, 10),
        event("m2", "claude-sonnet-5-5", 2, 7000, 1000),
        event("m2", "claude-sonnet-5-5", 0, 0, 0),  # a repeat of m2: its first event counts
        event("m3", "claude-haiku-4-5", 1, 50000, 0),  # a page digest, not the answering model
        {"type": "result", "total_cost_usd": 0.01},
    ]
    _jsonl(path, events)
    assert b3_context.context_tokens(path) == 8002.0
    assert b3_context.context_tokens(tmp_path / "missing.jsonl") is None


def test_a_rival_hearth_beat_says_who_was_ahead() -> None:
    hearth = {f"R1-{i:02d}" for i in range(1, 31)}
    grades = _full("cc_default", set()) + _full("cc_hearth_added", set())
    grades += _full("cc_hearth_public", hearth) + _full("cc_wigolo", set())
    readme = b3_readme.readme_block(b3_summary.summarise(grades, {}, flags=set()), LATER)
    assert (
        "**As Claude Code's only web tool, hearth held its own:** it got 30 of 360 right,"
        " against 0 for a similar tool (Wigolo 0). On this benchmark it was clearly ahead"
        " of it." in readme
    )
    assert "clearly behind" not in readme
    # The other way round, the lead says so: a loss is never softened into "held its own".
    grades = _full("cc_default", set()) + _full("cc_hearth_added", set())
    grades += _full("cc_hearth_public", set()) + _full("cc_wigolo", hearth)
    readme = b3_readme.readme_block(b3_summary.summarise(grades, {}, flags=set()), LATER)
    assert (
        "**As Claude Code's only web tool, hearth was clearly behind Wigolo:** it got 0" in readme
    )
    assert "held its own" not in readme


def test_a_row_is_named_only_when_one_typical_cost_is_at_least_twice_the_other() -> None:
    ratios = {"R1": 2.0, "R2": 1.99, "R3": 0.5, "R4": 0.51, "R5": 6.5}
    assert b3_row_cost.split(ratios) == (["R1", "R5"], ["R3"], ["R2", "R4"])


def _row_costs(hearth: dict[str, float], playwright: dict[str, float]) -> dict[str, Any]:
    grades = []
    for arm, costs in (("cc_hearth_public", hearth), ("cc_playwright", playwright)):
        grades += [replace(g, cost_usd=costs.get(g.row, 1.0)) for g in _full(arm, {"R1-01"})]
    return b3_summary.summarise(grades, {}, flags=set())


def test_the_readers_bullet_names_a_group_where_a_similar_tool_was_clearly_ahead() -> None:
    # Level overall (10 to 10), but Playwright alone right on 10 shop pages: p = 0.002 there.
    grades = _full("cc_default", set()) + _full("cc_hearth_added", set())
    hearth = _full("cc_hearth_public", {f"R1-{i:02d}" for i in range(1, 11)})
    grades += [replace(g, cost_usd=None) if g.id == "R3-01" else g for g in hearth]
    rival = _full("cc_playwright", {f"W1-{i:02d}" for i in range(1, 11)})
    grades += [replace(g, cost_usd=None) if g.id in {"R2-01", "R2-02"} else g for g in rival]
    text = b3_readme.readers_bullet(b3_summary.summarise(grades, {}, flags=set()))
    assert text.startswith("**As Claude Code's only web tool, hearth held its own:**")
    assert "it showed no measurable difference from Playwright MCP." in text
    assert (
        "On shop pages and pages that refuse automated readers, Playwright MCP was clearly"
        " ahead of hearth: 10 against 0 of 90." in text
    )
    assert "Chrome profile" not in text


def test_the_row_cost_sentence_follows_the_data_and_drops_empty_clauses() -> None:
    both = b3_row_cost.cost_rows_finding(_row_costs({"R7": 4.0}, {"R2": 3.0}))
    assert both == (
        "**Where the cost differs:** Playwright cost more on long PDFs (3.0\u00d7), and hearth"
        " cost more on package releases (4.0\u00d7); on the remaining kinds the gap was under"
        " 2\u00d7. Figures compare the typical cost per question of each kind."
    )
    rival_only = b3_row_cost.cost_rows_finding(_row_costs({}, {"R8": 2.0}))
    assert "Playwright cost more on long videos (2.0\u00d7); on the remaining kinds" in rival_only
    assert "hearth cost more" not in rival_only
    hearth_only = b3_row_cost.cost_rows_finding(_row_costs({"W3": 2.5}, {}))
    assert "Playwright cost more" not in hearth_only
    assert "hearth cost more on unreadable pages (2.5\u00d7)" in hearth_only
    level = b3_row_cost.cost_rows_finding(_row_costs({"R1": 1.9}, {}))
    assert "The gap was under 2\u00d7 on every kind." in level
    table = b3_row_cost.row_cost_table(_row_costs({}, {"R2": 3.0}))
    assert "| long PDFs | $1.000 | $3.000 | 3.0\u00d7 | 1.0 s | 1.0 s |" in table


def _own_browser_setups(own_correct: set[str], *, drop: str = "") -> dict[str, Any]:
    """hearth (Chrome on) right on R1-01..10 and W1-01..05, hearth (Chrome off) on R1 only;
    Playwright right on R1 and, attached to Chrome in pass 1, on W1-01..20."""
    r1 = {f"R1-{i:02d}" for i in range(1, 11)}
    grades = _full("cc_default", set()) + _full("cc_hearth_public", r1)
    grades += _full("cc_hearth3", r1 | {f"W1-{i:02d}" for i in range(1, 6)})
    grades += _full("cc_playwright", r1 | {f"W1-{i:02d}" for i in range(1, 21)})
    third = [g for g in _full("cc_playwright", own_correct, run_pass=3) if g.row.startswith("W")]
    return b3_summary.summarise([*grades, *(g for g in third if g.id != drop)], {}, flags=set())


def test_playwright_in_its_own_browser_is_reported_beside_the_attached_pass() -> None:
    own = _own_browser_setups({"W1-01", "W1-02", "W1-03"})["playwright_own_browser"]
    assert (own["status"], own["graded"], own["correct"]) == ("measured", 110, 3)
    assert (own["attached"]["graded"], own["attached"]["correct"]) == (110, 20)
    assert (own["against_attached"]["left_only"], own["against_attached"]["right_only"]) == (0, 17)
    assert (own["shipped"]["graded"], own["shipped"]["correct"]) == (360, 13)
    everything = own["against_hearth_only"]["all"]
    assert (everything["n"], everything["left_correct"], everything["right_correct"]) == (
        360,
        15,
        13,
    )
    assert (everything["left_only"], everything["right_only"]) == (2, 0)
    on_w = own["against_hearth_only"]["w"]
    assert (on_w["n"], on_w["left_correct"], on_w["right_correct"]) == (110, 5, 3)
    assert set(on_w["groups"]) == {"refused", "control"}
    public = own["against_hearth_public"]["all"]
    assert (public["left_correct"], public["right_correct"]) == (10, 13)


def test_the_own_browser_pass_counts_only_when_every_w_question_is_graded() -> None:
    summary = _own_browser_setups({"W1-01"}, drop="W3-20")
    assert summary["playwright_own_browser"] == {"status": "not measured yet", "graded": 109}
    assert summary["arms"]["cc_playwright"]["correct"] == 30  # pass 1 is untouched


def test_pass_three_grades_load_from_their_own_folders(tmp_path: Path) -> None:
    run = {
        "id": "W1-01",
        "row": "W1",
        "arm": "cc_playwright",
        "pass": 3,
        "valid": True,
        "outcome": "CORRECT",
        "seconds": 9.0,
        "cost_usd": 0.05,
        "calls": [],
    }
    _jsonl(tmp_path / "lanes" / "batch3-W1" / "runs.jsonl", [run])
    _jsonl(tmp_path / "grades3" / "W1" / "final.jsonl", [run])
    usage = {"input_tokens": 7, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    transcript = (
        tmp_path / "lanes" / "batch3-W1" / "transcripts" / "W1-01-cc_playwright-pass3.jsonl"
    )
    _jsonl(transcript, [{"type": "assistant", "message": {"usage": usage}}])
    [loaded] = b3_summary.load_grades(tmp_path)
    assert (loaded.id, loaded.arm, loaded.run_pass, loaded.context_tokens) == (
        "W1-01",
        "cc_playwright",
        3,
        7,
    )


def test_the_readme_and_method_page_add_the_own_browser_run() -> None:
    summary = _own_browser_setups({"W1-01", "W1-02", "W1-03"})
    # The README shows Playwright as shipped: pass 1 on R and T, its own browser (pass 3) on W.
    assert b3_readme.readers_bullet(summary).startswith(
        "**As Claude Code's only web tool, hearth held its own:** it got 10 of 360 right,"
        " against 13 for a similar tool (Playwright MCP 13)."
    )
    [(_, readers)] = b3_chart.headline_groups(summary)
    assert readers == ["cc_playwright_default", "cc_hearth_public"]
    chart = b3_chart.headline(summary, b3_chart.THEMES["dark"])
    assert "Playwright MCP: 13 of 360 correct" in chart and "Chrome on: 15" not in chart
    readme = b3_readme.readme_block(summary, LATER)
    assert "Chrome profile" in readme  # only the pointer to the method page
    assert "came from the Chrome profile" not in readme
    assert len(readme.splitlines()) <= 45
    line = b3_words.reader_finding(summary, "cc_playwright")
    assert line.endswith(
        "Run again in its own browser, its default, on the 110 shop, refusing and unreadable"
        " pages after the results (2026-12-14), it answered 3 of 110 there instead of 20, and"
        " 13 of 360 in all, against 15 for hearth only, Chrome on (only hearth right on 2, only"
        " Playwright MCP on 0, p = 0.5) and 10 for hearth only (only hearth right on 0, only"
        " Playwright MCP on 3, p = 0.25)."
    )
    assert "Run again" not in b3_words.reader_finding(summary, "cc_hearth_public")
    history = b3_names.planned_note([], "#amendments", own_browser=True)
    assert history.endswith(
        "Later on 2026-12-14, Playwright MCP was also run in its own browser, its default, on the"
        " 110 shop, refusing and unreadable pages, where it had driven the shared Chrome profile;"
        " that run is reported beside the main one."
    )
    assert "Later on" not in b3_names.planned_note([], "#amendments")
