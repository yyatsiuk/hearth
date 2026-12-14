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
from evals.capability.b3_details import WRITEUP, headline_alt, measured, picture
from evals.capability.b3_names import POST_RESULTS_MARK, ROW_SHORT, setup_name
from evals.capability.b3_tables import results_block
from evals.capability.b3_words import BASELINE, HEARTH_ONLY, PRIMARY, p_text, verdict

TIMES = "\u00d7"  # the multiplication sign, as in "1.9x the cost"
# The readers compared with hearth only in the README; hearth as installed is shown beside it.
RIVALS = ("cc_playwright", "cc_tavily", "cc_pagesift", "cc_wigolo", "cc_crawl4ai")
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SUMMARY = HERE / "b3-summary.json"


def primary_bullet(summary: dict[str, Any]) -> str:
    pair = b3_words.comparison(summary, PRIMARY)
    if pair is None:
        return ""
    added, alone, total = pair["left_correct"], pair["right_correct"], summary["tasks"]
    lead = {
        "ahead": f"Adding hearth to Claude Code raised correct answers from {alone} to {added}",
        "behind": f"Adding hearth to Claude Code lowered correct answers from {alone} to {added}",
    }.get(verdict(pair), f"With hearth added, Claude Code answered {added}; alone, {alone}")
    text = (
        f"**{lead} of {total}** (only the setup with hearth right on {pair['left_only']}, only"
        f" Claude Code alone on {pair['right_only']}, {p_text(pair['p'])})."
    )
    if "cc_hearth_installed" in measured(summary):
        installed = summary["arms"]["cc_hearth_installed"]["correct"]
        text += f" As installed, without Chrome{POST_RESULTS_MARK}: {installed}."
    return text


def gains_bullet(summary: dict[str, Any]) -> str:
    pair = b3_words.comparison(summary, PRIMARY)
    if pair is None:
        return ""
    ahead = b3_words.split_rows(pair)[0]
    if not ahead:
        return ""
    rows = pair["rows"]
    parts = [
        f"{ROW_SHORT[r]} {rows[r]['right_correct']} → {rows[r]['left_correct']} of {rows[r]['n']}"
        for r in ahead
    ]
    return "**Largest gains:** " + ", ".join(parts) + "."


def _ratio(medians: dict[str, Any], key: str) -> str:
    """Rival over hearth on the questions both got right, rounded once to one decimal."""
    rival, hearth = medians[key]["right"], medians[key]["left"]
    return f"{rival / hearth:.1f}{TIMES}" if rival is not None and hearth else ""


def _rival(summary: dict[str, Any], arm: str) -> str:
    pair = b3_words.comparison(summary, HEARTH_ONLY, arm)
    if pair is None:
        return ""
    text = f"{setup_name(arm)} {pair['right_correct']}"
    # verdict() is about the left side, hearth only: 'ahead' means hearth beat this rival.
    result = verdict(pair)
    label = {
        "ahead": f"hearth ahead, {p_text(pair['p'])}",
        "behind": f"ahead of hearth, {p_text(pair['p'])}",
    }.get(result, "no difference measured")
    text += f" ({label})"
    if result != "ahead":
        cost, tokens = _ratio(pair["medians"], "cost_usd"), _ratio(pair["medians"], "total_tokens")
        if cost and tokens:
            text += f" at {cost} the cost and {tokens} the tokens"
    return text


def readers_bullet(summary: dict[str, Any]) -> str:
    if HEARTH_ONLY not in measured(summary):
        return ""
    head = f"hearth with Chrome {summary['arms'][HEARTH_ONLY]['correct']}"
    if "cc_hearth_public" in measured(summary):
        public = summary["arms"]["cc_hearth_public"]["correct"]
        head += f" (as installed, without Chrome{POST_RESULTS_MARK}: {public})"
    rivals = sorted(
        (a for a in RIVALS if a in measured(summary)),
        key=lambda a: -summary["arms"][a]["correct"],
    )
    parts = [part for part in (_rival(summary, a) for a in rivals) if part]
    if not parts:
        return ""
    return (
        "**Against other readers**, each as Claude Code's only web tool: "
        + "; ".join([head, *parts])
        + "."
    )


def readme_block(summary: dict[str, Any]) -> str:
    """The README's short block: the chart, three lines of value, and links to the details."""
    total = summary["tasks"]
    bullets = [primary_bullet(summary), gains_bullet(summary), readers_bullet(summary)]
    footer = (
        f"{total} questions with answers in files, deep in long pages, on JavaScript pages and on"
        " pages that refuse automated readers. **Chrome**: hearth may read a page through a"
        " signed-out Chrome profile on the same machine (opt-in)."
    )
    lines = [picture("benchmark3", headline_alt(summary)), "", *(f"- {b}" for b in bullets if b)]
    if any(POST_RESULTS_MARK in line for line in lines):
        footer += (
            f" {POST_RESULTS_MARK} Added, or extended to all 360 questions, after the first results"
            " were seen."
        )
    footer += f" [Method, every setup, paired tests and caveats]({WRITEUP})"
    return "\n".join([*lines, "", footer])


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
