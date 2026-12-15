"""The generated result tables of benchmark 3's section in docs/BENCHMARKS.md."""

from typing import Any

from evals.capability.b3_details import detail_sections
from evals.capability.b3_names import (
    ARMS,
    GROUPS,
    ROWS,
    planned_note,
    setup_name,
)
from evals.capability.b3_row_cost import row_cost_table
from evals.capability.b3_words import (
    BASELINE,
    HEARTH_ONLY,
    PRIMARY,
    median_cells,
    money,
    p_text,
    row_result,
    verdict,
)

AMENDMENTS = "../evals/capability/PROTOCOL-3.md"
# Written before the draw (PROTOCOL-3, "Predictions written before the draw"): the rows where
# hearth was predicted ahead. Every other row was predicted to tie.
PREDICTED_AHEAD = {
    "cc_default": {"R1", "R3", "R4", "R5", "R7", "R8", "W1", "W2"},
    "cc_wigolo": {"R3", "R4", "R8", "W1", "W2"},
    "cc_playwright": {"R1", "R2", "R3", "R4", "R5", "R7", "R8", "T1"},
    "cc_crawl4ai": {"R3", "R4", "R7", "R8", "W1", "W2"},
}


def _line(*cells: object) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def _measured(summary: dict[str, Any]) -> list[str]:
    return [arm for arm, v in summary["arms"].items() if v["status"] == "measured"]


def _pairs(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [*summary.get("against_claude_code_alone", []), *summary.get("against_hearth_only", [])]


def arms_table(summary: dict[str, Any]) -> list[str]:
    lines = [
        _line("Setup", "Web tools", "Graded", "Correct", "Wrong", "No answer", "95% interval"),
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for arm, counts in summary["arms"].items():
        if counts["status"] != "measured":
            lines.append(
                _line(setup_name(arm), ARMS[arm].tools, "not measured yet", "", "", "", "")
            )
            continue
        low, high = counts["wilson95"]
        lines.append(
            _line(
                setup_name(arm),
                ARMS[arm].tools,
                counts["graded"],
                counts["correct"],
                counts["wrong"],
                counts["no_answer"],
                f"{low:.1%} to {high:.1%}",
            )
        )
    note = (
        "The first three setups keep Claude Code's own tools; the others keep only its Read tool"
        " and one reader."
    )
    return [*lines, "", note]


def rows_table(summary: dict[str, Any]) -> list[str]:
    others = list(summary.get("against_claude_code_alone", []))
    head = ["Question group", "Questions", setup_name(BASELINE)]
    head += [f"{setup_name(p['left'])}, against alone" for p in others]
    lines = [_line(*head), "|---|---:|---:|" + "---|" * len(others)]
    base = summary["arms"][BASELINE]["rows"]
    for row, label in ROWS.items():
        cells = [label, base[row]["graded"], base[row]["correct"]]
        cells += [row_result(p["rows"][row]) for p in others]
        lines.append(_line(*cells))
    for group, label in GROUPS.items():
        cells = [f"**{label}**", sum(base[r]["graded"] for r in summary["groups"][group])]
        cells.append(sum(base[r]["correct"] for r in summary["groups"][group]))
        cells += [row_result(p["groups"][group]) for p in others]
        lines.append(_line(*cells))
    return lines


def _pair_line(name: str, pair: dict[str, Any]) -> str:
    return _line(
        name,
        pair["n"],
        pair["left_correct"],
        pair["right_correct"],
        pair["both"],
        pair["left_only"],
        pair["right_only"],
        pair["neither"],
        p_text(pair["p"]),
    )


def paired_table(summary: dict[str, Any]) -> list[str]:
    lines = [
        _line(
            "First against second",
            "Questions",
            "First right",
            "Second right",
            "Both",
            "Only first",
            "Only second",
            "Neither",
            "Exact sign test",
        ),
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for pair in _pairs(summary):
        lines.append(_pair_line(f"{setup_name(pair['left'])} / {setup_name(pair['right'])}", pair))
    denials = summary.get("permission_denials", {})
    for pair in denials.get("without_those_runs", []):
        name = f"{setup_name(pair['left'])} / {setup_name(pair['right'])}, without refused runs"
        lines.append(_pair_line(name, pair))
    repeat = summary.get("repeat")
    if repeat:
        names = f"{setup_name(repeat['left'])} / {setup_name(repeat['right'])}"
        lines.append(_pair_line(f"{names}, second pass", repeat["second_pass"]))
        lines.append(
            _pair_line(f"{names}, same questions, first pass", repeat["first_pass_same_tasks"])
        )
    return lines


PER_QUESTION_NOTE = (
    "These figures cover every pass-1 run of a setup, right or wrong. **Context** is the input of"
    " the last request the main model made (new, cache-read and cache-written tokens): how much"
    " it was holding when it answered. **Tokens processed** adds up every token of every request,"
    " cached re-reads included; a cache re-read is billed at a small fraction of new input, so"
    " tokens processed and cost diverge. Cost is given as a mean and a total, so expensive"
    " questions count, and as a median. The table of questions both arms got right, further"
    " down, compares two setups on the same questions only, the ones both answered correctly."
    " A run with no token or cost record is left out of those figures only; the last column"
    " counts them."
)
CACHE_NOTE = (
    "The bench ran with a warm prompt cache, so the size of each tool's instructions is billed"
    " mostly at the cache-read price. A first question in a cold session costs more, especially"
    " for large tool lists. The cost of the setups with Claude Code's own web tools includes"
    " WebSearch's $0.01 per search."
)


def per_question_table(summary: dict[str, Any]) -> list[str]:
    """Time, context, cost and tokens processed per question over a setup's pass-1 runs."""
    lines = [
        _line(
            "Setup",
            "Median time",
            "Median context",
            "Mean cost",
            "Median cost",
            f"Total cost ({summary['tasks']})",
            "Median tokens processed (all requests, incl. cached re-reads)",
            "No token or cost record",
        ),
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in _measured(summary):
        stats = summary["arms"][arm]["per_question"]
        lines.append(
            _line(
                setup_name(arm),
                f"{stats['seconds']:.1f} s",
                f"{stats['context_tokens'] / 1000:.1f}k",
                money(stats["cost_usd_mean"]),
                money(stats["cost_usd"]),
                f"${stats['cost_usd_total']:.2f}",
                f"{stats['total_tokens'] / 1000:.1f}k",
                max(stats["total_tokens_missing"], stats["cost_usd_missing"]),
            )
        )
    return [*lines, "", PER_QUESTION_NOTE, "", CACHE_NOTE]


def cost_table(summary: dict[str, Any]) -> list[str]:
    lines = [
        _line("First / second", "Both right", "Median cost", "Median time", "Median tokens"),
        "|---|---:|---|---|---|",
    ]
    for pair in _pairs(summary):
        name = f"{setup_name(pair['left'])} / {setup_name(pair['right'])}"
        medians = pair["medians"]
        lines.append(_line(name, medians["both_correct"], *median_cells(medians)))
    return lines


def _held(predicted_ahead: bool, pair: dict[str, Any]) -> str:
    result = verdict(pair)
    if predicted_ahead:
        return "held" if result == "ahead" else "did not hold"
    return "held" if result == "none" else "did not hold"


def predictions_table(summary: dict[str, Any]) -> list[str]:
    """PROTOCOL-3's four pre-registered columns: Claude Code + hearth, Chrome on against alone,
    and hearth only, Chrome on against Wigolo, Playwright MCP and Crawl4AI."""
    columns: list[
        tuple[str, str, str]
    ] = []  # (heading, arm whose rows hold the pair, prediction key)
    by_arm = {p["left"]: p for p in summary.get("against_claude_code_alone", [])}
    if PRIMARY in by_arm:
        columns.append((f"{setup_name(PRIMARY)} against alone", PRIMARY, BASELINE))
    rivals = {p["right"]: p for p in summary.get("against_hearth_only", [])}
    for arm in ("cc_wigolo", "cc_playwright", "cc_crawl4ai"):
        if arm in rivals:
            columns.append((f"{setup_name(HEARTH_ONLY)} against {setup_name(arm)}", arm, arm))
    lines = [_line("Question group", *(h for h, _, _ in columns)), "|---|" + "---|" * len(columns)]
    held = total = 0
    for row, label in ROWS.items():
        cells = [label]
        for _, arm, key in columns:
            # A rival column is hearth only against that rival, never the rival against alone.
            pair = (by_arm[arm] if key == BASELINE else rivals[arm])["rows"][row]
            ahead = row in PREDICTED_AHEAD[key]
            outcome = _held(ahead, pair)
            held += outcome == "held"
            total += 1
            predicted = "hearth ahead" if ahead else "tie"
            cells.append(f"{predicted}: {outcome}. {row_result(pair)}")
        lines.append(_line(*cells))
    return [*lines, "", f"{held} of {total} row predictions held."]


def other_agents(summary: dict[str, Any]) -> list[str]:
    """Grok and Codex keep their own smaller question sets; below 360 they are labelled partial."""
    names = {"grok": "Grok in Cursor", "codex": "Codex"}
    lines = []
    for key, name in names.items():
        pair = summary.get("other_harnesses", {}).get(key, {})
        if pair.get("status") not in ("measured", "partial"):
            lines.append(f"- {name}: not yet run on all 360 questions; results to come.")
            continue
        label = "partial, " if pair["status"] == "partial" else ""
        lines.append(
            f"- {name} ({label}{pair['n']} of 360 questions): with hearth"
            f" {pair['left_correct']}, without {pair['right_correct']}; only with hearth right"
            f" {pair['left_only']}, only without {pair['right_only']}, {p_text(pair['p'])}."
            f" {row_result(pair).split(' (')[0]}."
        )
    return lines


def results_block(summary: dict[str, Any]) -> str:
    if BASELINE not in _measured(summary):
        return "Claude Code alone is not measured yet, so no comparison is shown."
    own = summary.get("playwright_own_browser", {}).get("status") == "measured"
    planned = planned_note(_measured(summary), AMENDMENTS, own)
    sections = [
        *detail_sections(summary),
        ("Every setup", [*arms_table(summary), "", planned, "", *per_question_table(summary)]),
        ("Every question group, against Claude Code alone", rows_table(summary)),
        ("Paired tests", paired_table(summary)),
        ("Cost, time and tokens on questions both arms got right", cost_table(summary)),
        ("hearth only, Chrome on and Playwright MCP, row by row", row_cost_table(summary)),
        ("Predictions written before the draw", predictions_table(summary)),
        ("Other agents (partial)", other_agents(summary)),
    ]
    lines: list[str] = []
    for title, table in sections:
        if not table:
            continue
        lines.extend([f"#### {title}", "", *table, ""])
    return "\n".join(lines).rstrip()
