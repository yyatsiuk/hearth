"""The latest run of benchmark 3's main comparison, in words, from b3-1226-summary.json.

Claude Code alone against Claude Code with hearth, run again on the same questions. The files
hold counts only. The README shows the latest run alone; the runs before it (b3-1225-summary.json
and 14 December) stay in docs/BENCHMARKS.md.
"""

from datetime import date
from pathlib import Path
from typing import Any

from evals.capability.b3_words import money, p_text

HERE = Path(__file__).resolve().parent
LATEST = HERE / "b3-1226-summary.json"
EARLIER = HERE / "b3-1225-summary.json"
ANCHOR = "docs/BENCHMARKS.md#claude-code-with-and-without-hearth-2026-12-26"
RULE_CHANGE = (
    "**Rule changed after the results, 26 December.** Many answers to the code questions gave"
    " the same block twice, once in the text and once in the final answer line, and were graded"
    " wrong for it. The same block given twice now counts as one. Every saved answer of every"
    " tool was graded again, on all dates: 246 → 249 for Claude Code alone and 296 → 302 with"
    " hearth on 26 December, 240 → 244 and 291 → 297 on 25 December; on 14 December each tool"
    " gained 3 to 7."
)


def day(latest: dict[str, Any], *, year: bool = True) -> str:
    when = date.fromisoformat(latest["date"])
    text = f"{when.day} {when:%B}"
    return f"{text} {when.year}" if year else text


def pair(latest: dict[str, Any]) -> dict[str, Any]:
    """The comparison in the shape `b3_words.verdict` reads, hearth on the left."""
    paired = latest["paired"]
    return {
        "left_correct": latest["with"]["correct"],
        "right_correct": latest["alone"]["correct"],
        "left_only": paired["only_with"],
        "right_only": paired["only_alone"],
        "p": paired["p"],
    }


def readme_lines(latest: dict[str, Any]) -> list[str]:
    alone, added, total = latest["alone"], latest["with"], latest["tasks"]
    then = f"{alone['median_seconds']:.1f} s and {money(alone['median_cost_usd'])}"
    now = f"{added['median_seconds']:.1f} s and cost {money(added['median_cost_usd'])}"
    return [
        f"**{day(latest)}, hearth {latest['hearth']}.** We gave Claude Code {total} questions"
        " whose answers web tools often miss, with its own web tools alone and with hearth added."
        f" With hearth it got {added['correct']} right instead of {alone['correct']}, and the"
        f" typical question (the median) took {now} instead of {then}.",
        "",
        "| | Claude Code alone | Claude Code + hearth |",
        "|---|---:|---:|",
        f"| Correct of {total} | {alone['correct']} | {added['correct']} |",
        f"| Typical time per question | {alone['median_seconds']:.1f} s |"
        f" {added['median_seconds']:.1f} s |",
        f"| Typical cost per question | {money(alone['median_cost_usd'])} |"
        f" {money(added['median_cost_usd'])} |",
        "",
        f"hearth {latest['hearth']} is {latest['build']}. Same questions, same day,"
        f" {latest['model']} in Claude Code {latest['claude_code']}, at most 5 minutes and 25"
        " turns a question. Exact answers such as numbers and code were checked by script, the"
        " rest graded by Claude alone.",
    ]


def _table(latest: dict[str, Any]) -> list[str]:
    alone, added = latest["alone"], latest["with"]
    rows = [
        (f"Correct of {latest['tasks']}", "correct", "{}"),
        ("Wrong", "wrong", "{}"),
        ("No answer", "no_answer", "{}"),
        ("Median time per question", "median_seconds", "{:.1f} s"),
        ("Median cost per question", "median_cost_usd", "${:.3f}"),
        ("Total cost", "total_cost_usd", "${:.2f}"),
        ("Runs without a logged cost", "runs_without_cost", "{}"),
    ]
    return [
        "| | Claude Code alone | Claude Code + hearth |",
        "|---|---:|---:|",
        *(f"| {name} | {f.format(alone[k])} | {f.format(added[k])} |" for name, k, f in rows),
    ]


def _only(run: dict[str, Any]) -> str:
    paired = run["paired"]
    return (
        f"Only the setup with hearth was right on {paired['only_with']} questions, only Claude"
        f" Code alone on {paired['only_alone']} ({p_text(paired['p'])}, exact sign test)."
    )


def _earlier(run: dict[str, Any]) -> list[str]:
    """The run before the latest one, with hearth as the only web tool beside it."""
    alone, added, only = run["alone"], run["with"], run["hearth_only"]
    version = run["hearth"]
    return [
        f"### The same comparison on {day(run)}, hearth {version}",
        "",
        *_table(run),
        "",
        _only(run),
        "",
        "The 14 December answers graded by Claude alone give"
        f" {alone['correct_14_december_claude_only']} and"
        f" {added['correct_14_december_claude_only']}.",
        "",
        f"**hearth as the only web tool, run again.** hearth {version} got {only['correct']}"
        f" of {run['tasks']} and the 14 December code, run again the same day,"
        f" {only['correct_14_december_code']}. That difference is noise (only the new version"
        f" right on {only['only_new']}, only the old on {only['only_old']},"
        f" {p_text(only['p'])}). The same answers as 14 December's, graded by Claude alone,"
        f" gave {only['correct_14_december_claude_only']} then. Questions whose runs ended"
        " while the computer slept were run again in both versions. No other tool was run"
        " again.",
    ]


def benchmarks_block(latest: dict[str, Any], earlier: dict[str, Any], history: list[str]) -> str:
    """The method page's section; `history` is the oldest comparison, already in words."""
    version = latest["hearth"]
    return "\n".join(
        [
            f"The main comparison of benchmark 3 (below), run again on {day(latest)} with hearth"
            f" {version} on the same {latest['tasks']} questions. hearth {version} is"
            f" {latest['build']}.",
            "",
            *_table(latest),
            "",
            _only(latest),
            "",
            f"**Method.** {latest['model']} in Claude Code {latest['claude_code']}, with benchmark"
            " 3's prompt and limits. Both setups ran on the same day, four questions at a time,"
            f" taking turns. hearth {version} ran with its default settings (Chrome off),"
            " installed from source rather than from PyPI, with its own search settings. Total"
            " cost leaves out runs without a logged cost.",
            "",
            "**Judge: Claude alone.** Answers a script can check (numbers, codes, dates, code"
            " blocks) are checked as before; Claude grades the others, one vote each, with no"
            " second grader. Grok, the second grader on 14 December, was dropped because it is"
            " not part of what is measured.",
            "",
            RULE_CHANGE,
            "",
            *_earlier(earlier),
            "",
            "### The same comparison on 14 December 2026",
            "",
            *(f"- {line}" for line in history if line),
        ]
    )
