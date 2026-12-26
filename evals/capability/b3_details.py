"""The long-form benchmark 3 findings and tables, written into docs/BENCHMARKS.md.

The README block (b3_report.readme_block) keeps only the headline lines and links here.
"""

from typing import Any

from evals.capability import b3_words
from evals.capability.b3_chart import CHART_DAY, headline_groups
from evals.capability.b3_names import (
    ARMS,
    ONE_READER,
    OWN_TOOLS,
    setup_name,
)
from evals.capability.b3_row_cost import cost_rows_finding
from evals.capability.b3_words import BASELINE, HEARTH_ONLY, PRIMARY, p_text, shown

WRITEUP = "docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14"
NOT_RUN = "Firecrawl: not measured; its free credits (559) do not cover 360 questions."
SHORT = {BASELINE: "Claude Code alone", HEARTH_ONLY: "hearth only, Chrome on"}
OTHER_AGENTS = "Grok and Codex: not yet run on all 360 questions; results to come."
TOKENS_NOTE = (
    "Tokens count every input, cached input and output token of a run, including the page"
    " digests Claude Code's WebFetch makes with a smaller model. Every setup ran Claude Sonnet"
    " 5.5 with 300 seconds and 25 turns a question; Claude Code alone kept its default tools"
    " and automatic permission mode, as shipped."
)


def measured(summary: dict[str, Any]) -> list[str]:
    return [arm for arm, v in summary["arms"].items() if v["status"] == "measured"]


def picture(stem: str, alt: str, prefix: str = "") -> str:
    """A light and dark chart pair in five lines; `prefix` is "../" from docs/."""
    path = f"{prefix}assets/{stem}"
    return "\n".join(
        [
            '<p align="center"><picture>',
            f'  <source media="(prefers-color-scheme: dark)" srcset="{path}-dark.svg">',
            f'  <source media="(prefers-color-scheme: light)" srcset="{path}-light.svg">',
            f'  <img src="{path}-light.svg" width="560" alt="{alt}">',
            "</picture></p>",
        ]
    )


def headline_alt(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    groups = []
    for (head, _), arms in headline_groups(summary):
        parts = [f"{setup_name(a)} {shown(summary, a)['correct']}" for a in arms]
        groups.append(f"{head}: " + ", ".join(parts))
    return f"Correct answers out of {total}, {CHART_DAY}. " + ". ".join(groups) + "."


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
        cost_rows_finding(summary),
    ]
    return [f"- {item}" for item in items if item]


def readers_section(summary: dict[str, Any]) -> list[str]:
    lines = [
        "The same Claude Code with its built-in web tools and shell off, and one reader as its"
        " only way to the web.",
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


def detail_sections(summary: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Findings, the group chart and the two setup tables: what the short README leaves out."""
    found = findings(summary)
    if PRIMARY in measured(summary):
        alt = f"Correct share per question group, {setup_name(BASELINE)} and {setup_name(PRIMARY)}."
        found = [*found, "", picture("benchmark3-groups", alt, prefix="../")]
    own = _table(summary, OWN_TOOLS, BASELINE)
    waiting = waiting_line(summary, OWN_TOOLS)
    if waiting:
        own = [*own, "", waiting]
    readers = readers_section(summary)
    return [
        ("Findings", found),
        ("With Claude Code's own tools", own),
        ("One reader each", [*readers, "", TOKENS_NOTE, "", OTHER_AGENTS]),
    ]
