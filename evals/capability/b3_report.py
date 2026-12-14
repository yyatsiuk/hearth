"""Write benchmark 3's charts and generated Markdown from evals/capability/b3-summary.json.

    uv run python -m evals.capability.b3_summary   # recount the private grades (counts only)
    uv run python -m evals.capability.b3_report    # charts, README block, BENCHMARKS tables
    uv run python -m evals.capability.b3_report --check   # exit 1 if any output is stale

Only the text between the `b3-...:start` and `b3-...:end` markers is generated.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.capability import b3_chart, b3_words
from evals.capability.b3_names import (
    ARMS,
    ONE_READER,
    OWN_TOOLS,
    POST_RESULTS_MARK,
    post_results_note,
    setup_name,
)
from evals.capability.b3_tables import results_block
from evals.capability.b3_words import BASELINE, HEARTH_ONLY, PRIMARY, p_text

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SUMMARY = HERE / "b3-summary.json"
WRITEUP = "docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14"
NOT_RUN = "Firecrawl: not measured; its free credits (559) do not cover 360 questions."
SHORT = {BASELINE: "Claude Code alone", HEARTH_ONLY: "hearth with Chrome"}
OTHER_AGENTS = "Grok and Codex: not yet run on all 360 questions; results to come."


def measured(summary: dict[str, Any]) -> list[str]:
    return [arm for arm, v in summary["arms"].items() if v["status"] == "measured"]


def picture(stem: str, alt: str) -> str:
    return "\n".join(
        [
            '<p align="center">',
            "  <picture>",
            f'    <source media="(prefers-color-scheme: dark)" srcset="assets/{stem}-dark.svg">',
            f'    <source media="(prefers-color-scheme: light)" srcset="assets/{stem}-light.svg">',
            f'    <img src="assets/{stem}-light.svg" width="560" alt="{alt}">',
            "  </picture>",
            "</p>",
        ]
    )


def headline_alt(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    parts = [f"{setup_name(a)} {summary['arms'][a]['correct']}" for a in measured(summary)]
    return f"Correct answers out of {total}: " + ", ".join(parts) + "."


def _table(summary: dict[str, Any], setups: tuple[str, ...], against: str) -> list[str]:
    """One row per measured setup; the pair columns compare it with `against`."""
    total, other = summary["tasks"], SHORT.get(against, setup_name(against))
    lines = [
        f"| Setup | Web tools | Correct of {total} | 95% interval | Only this right / only"
        f" {other} right | Where both right: median cost, time, tokens (this / {other}) |",
        "|---|---|---:|---|---|---|",
    ]
    for arm in (a for a in setups if a in measured(summary)):
        counts = summary["arms"][arm]
        low, high = counts["wilson95"]
        cells = [setup_name(arm), ARMS[arm].tools, str(counts["correct"])]
        cells.append(f"{low:.0%} to {high:.0%}")
        pair = _against(summary, arm, against)
        if pair is None:
            cells.extend(["—", "—"])
        else:
            cells.append(f"{pair['this_only']} / {pair['that_only']} ({p_text(pair['p'])})")
            cells.append(", ".join(b3_words.median_cells(pair["medians"])))
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _against(summary: dict[str, Any], arm: str, against: str) -> dict[str, Any] | None:
    """The pair of `arm` and `against`, turned so that 'this' is `arm`."""
    if arm == against:
        return None
    pair = b3_words.comparison(summary, arm, against)
    if pair is not None:
        return {**pair, "this_only": pair["left_only"], "that_only": pair["right_only"]}
    pair = b3_words.comparison(summary, against, arm)
    if pair is None:
        return None
    medians = {
        key: {**value, "left": value["right"], "right": value["left"]}
        if isinstance(value, dict)
        else value
        for key, value in pair["medians"].items()
    }
    return {
        **pair,
        "medians": medians,
        "this_only": pair["right_only"],
        "that_only": pair["left_only"],
    }


def waiting_line(summary: dict[str, Any], setups: tuple[str, ...]) -> str:
    waiting = [setup_name(a) for a in setups if a not in measured(summary)]
    if not waiting:
        return ""
    return (
        "Not measured yet (a setup is shown once all 360 of its answers are graded): "
        + "; ".join(waiting)
        + "."
    )


def findings(summary: dict[str, Any]) -> list[str]:
    items = [
        b3_words.headline(summary),
        b3_words.installed_finding(summary),
        b3_words.gains_finding(summary),
        b3_words.failure_finding(summary),
        b3_words.level_finding(summary),
        b3_words.denial_finding(summary),
        b3_words.repeat_finding(summary),
        b3_words.cost_finding(summary),
    ]
    return [f"- {item}" for item in items if item]


def readers_section(summary: dict[str, Any]) -> list[str]:
    lines = [
        "**One reader each.** The same Claude Code with its built-in web tools and shell off,"
        " and one reader as its only way to the web.",
        "",
    ]
    if HEARTH_ONLY in measured(summary):
        lines.extend([*_table(summary, ONE_READER, HEARTH_ONLY), ""])
    rivals = [b3_words.reader_finding(summary, a) for a in ONE_READER if a in measured(summary)]
    lines.extend(f"- {line}" for line in rivals if line)
    if any(rivals):
        lines.append("")
    waiting = waiting_line(summary, ONE_READER)
    tail = f"hearth itself reads pages with the Playwright library. {NOT_RUN}"
    lines.append(f"{waiting} {tail}" if waiting else tail)
    return lines


def readme_block(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    lines = [
        "### Hard reading tasks (2026-12-14)",
        "",
        f"We asked Claude Code {total} questions whose answers sit where web tools often miss them:"
        " in files, deep in long pages, on pages that need JavaScript and on pages that refuse"
        " automated readers.",
        "",
        "**Chrome** below is an opt-in setting that lets hearth read a page in a Chrome profile on"
        " the same machine; here a signed-out profile. Shop and refusing pages were read through a"
        " Chrome on the same machine. Those groups favour browser setups by construction: their"
        " answers were captured in a real browser, and a refusing page was kept only if one could"
        " read it.",
        "",
        picture("benchmark3", headline_alt(summary)),
        "",
        *findings(summary),
        "",
    ]
    if PRIMARY in measured(summary):
        alt = f"Correct share per question group, {setup_name(BASELINE)} and {setup_name(PRIMARY)}."
        lines.extend([picture("benchmark3-groups", alt), ""])
    lines.extend(["**With Claude Code's own tools.**", ""])
    lines.extend([*_table(summary, OWN_TOOLS, BASELINE), ""])
    waiting = waiting_line(summary, OWN_TOOLS)
    if waiting:
        lines.extend([waiting, ""])
    lines.extend([*readers_section(summary), ""])
    if any(POST_RESULTS_MARK in line for line in lines):
        lines.extend([post_results_note(WRITEUP), ""])
    lines.append(
        "Tokens count every input, cached input and output token of a run, including the page"
        " digests Claude Code's WebFetch makes with a smaller model. Every setup ran Claude Sonnet"
        " 5.5 with 300 seconds and 25 turns a question; Claude Code alone kept its default tools"
        " and automatic permission mode, as shipped."
    )
    lines.extend(["", OTHER_AGENTS, ""])
    lines.append(
        "An earlier benchmark on 190 questions, 100 of them random pages from Python package"
        " documentation and Hacker News links, gave Claude Code with hearth 181, with a"
        " pre-approved network shell 170 and with WebSearch and WebFetch only 158."
    )
    lines.extend(
        [
            "",
            "We chose the question groups, so these questions are not a sample of the web."
            f" [Method, every question group, paired tests, predictions and caveats]({WRITEUP})",
        ]
    )
    return "\n".join(lines)


def splice(document: str, name: str, body: str) -> str:
    start, end = f"<!-- b3-{name}:start -->", f"<!-- b3-{name}:end -->"
    head, found, rest = document.partition(start)
    _, closed, tail = rest.partition(end)
    if not found or not closed:
        raise ValueError(f"markers for b3-{name} are missing")
    return f"{head}{start}\n{body}\n{end}{tail}"


def outputs(summary: dict[str, Any]) -> dict[Path, str]:
    files: dict[Path, str] = {}
    for variant, theme in b3_chart.THEMES.items():
        files[REPO / "assets" / f"benchmark3-{variant}.svg"] = b3_chart.headline(summary, theme)
        if PRIMARY in measured(summary):
            files[REPO / "assets" / f"benchmark3-groups-{variant}.svg"] = b3_chart.by_row(
                summary, theme, BASELINE, PRIMARY
            )
    readme = REPO / "README.md"
    files[readme] = splice(readme.read_text(encoding="utf-8"), "readme", readme_block(summary))
    bench = REPO / "docs" / "BENCHMARKS.md"
    files[bench] = splice(bench.read_text(encoding="utf-8"), "results", results_block(summary))
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary", type=Path, default=SUMMARY)
    parser.add_argument("--check", action="store_true", help="exit 1 if any output is stale")
    args = parser.parse_args()
    summary = json.loads(args.summary.read_text(encoding="utf-8"))
    stale = []
    for path, content in outputs(summary).items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == content:
            continue
        stale.append(path.relative_to(REPO))
        if not args.check:
            path.write_text(content, encoding="utf-8")
    if args.check and stale:
        sys.exit("stale: " + ", ".join(map(str, stale)))
    print(f"{'stale' if args.check else 'wrote'}: {', '.join(map(str, stale)) or 'nothing'}")


if __name__ == "__main__":
    main()
