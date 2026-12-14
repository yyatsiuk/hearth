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
from evals.capability.b3_names import ARMS
from evals.capability.b3_tables import results_block
from evals.capability.b3_words import BASELINE, PRIMARY, p_text

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SUMMARY = HERE / "b3-summary.json"
WRITEUP = "docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14"
NOT_RUN = "Firecrawl: not measured; its free credits (559) do not cover 360 questions."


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
    parts = [f"{ARMS[a].label} {summary['arms'][a]['correct']}" for a in measured(summary)]
    return f"Correct answers out of {total}: " + ", ".join(parts) + "."


def reader_table(summary: dict[str, Any]) -> list[str]:
    total = summary["tasks"]
    lines = [
        f"| Arm | Web tools | Correct of {total} | 95% interval | Only this right / only Claude"
        " Code alone right | Where both right: median cost, time, tokens (this / alone) |",
        "|---|---|---:|---|---|---|",
    ]
    for arm in measured(summary):
        counts = summary["arms"][arm]
        low, high = counts["wilson95"]
        cells = [ARMS[arm].label, ARMS[arm].tools, str(counts["correct"])]
        cells.append(f"{low:.0%} to {high:.0%}")
        pair = b3_words.comparison(summary, arm)
        if pair is None:
            cells.extend(["—", "—"])
        else:
            cells.append(f"{pair['left_only']} / {pair['right_only']} ({p_text(pair['p'])})")
            cells.append(", ".join(b3_words.median_cells(pair["medians"])))
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def unmeasured_line(summary: dict[str, Any]) -> str:
    waiting = [ARMS[a].label for a, v in summary["arms"].items() if v["status"] != "measured"]
    text = ""
    if waiting:
        text = (
            "Not measured yet (an arm is shown once all 360 of its answers are graded): "
            + "; ".join(waiting)
            + ". "
        )
    if "cc_playwright" not in measured(summary):
        text += "hearth itself reads pages with the Playwright library. "
    return text + NOT_RUN


def other_agents_line(summary: dict[str, Any]) -> str:
    other = summary.get("other_harnesses", {})
    parts = []
    grok = other.get("grok", {})
    if grok.get("status") == "measured":
        parts.append(f"Grok in Cursor, {grok['n']} questions: {grok['verdict']} with hearth.")
    else:
        parts.append("Grok in Cursor: not measured yet.")
    codex = other.get("codex", {})
    parts.append(
        f"Codex: {codex['n']} questions, {codex['verdict']}."
        if codex.get("status") == "measured"
        else "Codex: not measured yet."
    )
    return "Other agents. " + " ".join(parts)


def findings(summary: dict[str, Any]) -> list[str]:
    items = [
        b3_words.headline(summary),
        b3_words.rows_finding(summary),
        b3_words.denial_finding(summary),
        b3_words.repeat_finding(summary),
        b3_words.tool_choice_finding(summary),
    ]
    for arm in ("cc_playwright", "cc_wigolo", "cc_crawl4ai", "cc_tavily", "cc_pagesift"):
        if arm in measured(summary):
            items.append(b3_words.reader_finding(summary, arm))
    if "cc_playwright" in measured(summary):
        items.append("hearth itself reads pages with the Playwright library.")
    return [f"- {item}" for item in items if item]


def readme_block(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    lines = [
        "### Hard reading tasks (2026-12-14)",
        "",
        f"We asked Claude Code {total} questions whose answers sit where web tools often miss them:"
        " in files, deep in long pages, on pages that need JavaScript and on pages that refuse"
        " automated readers. Each arm answered each question once, and graders marked every"
        " answer correct, wrong or no answer. A script drew the pages from public lists and kept"
        " them for fixed page properties, never for any arm's result. We chose the categories, so"
        " this is not a sample of the web.",
        "",
        "**Chrome** below is an opt-in setting that lets hearth read a page in a Chrome profile on"
        " the same machine; here a signed-out profile. Shop and refusing pages were read through a"
        " Chrome on the same machine. Those groups favour browser arms by construction: their"
        " answers were captured in a real browser, and a refusing page was kept only if one could"
        " read it.",
        "",
        picture("benchmark3", headline_alt(summary)),
        "",
        *findings(summary),
        "",
    ]
    if PRIMARY in measured(summary):
        alt = f"Correct share per question group, {ARMS[BASELINE].label} and {ARMS[PRIMARY].label}."
        lines.extend([picture("benchmark3-groups", alt), ""])
    lines.extend([*reader_table(summary), ""])
    lines.append(
        "Tokens count every input, cached input and output token of a run, including the page"
        " digests Claude Code's WebFetch makes with a smaller model. Each arm ran Claude Sonnet"
        " 5.5 with 300 seconds and 25 turns a question; Claude Code alone kept its default tools"
        " and automatic permission mode, as shipped."
    )
    lines.extend(["", unmeasured_line(summary), "", other_agents_line(summary), ""])
    lines.append(
        "An earlier benchmark on 190 questions, 100 of them random pages from Python package"
        " documentation and Hacker News links, gave Claude Code with hearth 181, with a"
        " pre-approved network shell 170 and with WebSearch and WebFetch only 158."
    )
    lines.extend(
        ["", f"[Method, every question group, paired tests, predictions and caveats]({WRITEUP})"]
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
