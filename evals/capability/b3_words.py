"""Sentences and table cells for benchmark 3, built only from the counts in b3-summary.json."""

from typing import Any

from evals.capability.b3_names import ARMS, ROWS

PRIMARY = "cc_hearth_added"
HEARTH_ONLY = "cc_hearth3"
BASELINE = "cc_default"
TOOL_WORDS = {"Bash": "shell commands", "WebFetch": "fetches", "WebSearch": "searches"}


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def p_text(p: float) -> str:
    return "p < 0.001" if p < 0.001 else f"p = {p:.2g}"


def money(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.3f}"


def seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f} s"


def tokens(value: float | None) -> str:
    return "n/a" if value is None else f"{value / 1000:.0f}k"


def median_cells(medians: dict[str, Any]) -> list[str]:
    """Cost, time and tokens as 'first / second' cells."""
    return [
        f"{show(medians[key]['left'])} / {show(medians[key]['right'])}"
        for key, show in (("cost_usd", money), ("seconds", seconds), ("total_tokens", tokens))
    ]


def comparison(summary: dict[str, Any], left: str, right: str = BASELINE) -> dict[str, Any] | None:
    for key in ("against_claude_code_alone", "against_hearth_only"):
        for pair in summary.get(key, []):
            if pair["left"] == left and pair["right"] == right:
                return dict(pair)
    return None


def verdict(pair: dict[str, Any]) -> str:
    """'ahead', 'behind' or 'none' for the left arm, at the protocol's p < 0.05."""
    if pair["p"] >= 0.05 or pair["left_only"] == pair["right_only"]:
        return "none"
    return "ahead" if pair["left_only"] > pair["right_only"] else "behind"


def row_result(pair: dict[str, Any]) -> str:
    """The protocol's row wording: winner first, or no difference, with both counts."""
    counts = f"{pair['left_correct']} and {pair['right_correct']} of {pair['n']}"
    result = verdict(pair)
    if result == "none":
        return f"No difference measured ({counts})"
    words = "Ahead" if result == "ahead" else "Behind"
    return f"{words} ({counts}; {pair['left_only']} to {pair['right_only']}, {p_text(pair['p'])})"


def headline(summary: dict[str, Any]) -> str:
    pair = comparison(summary, PRIMARY)
    if pair is None:
        return ""
    alone, added = pair["right_correct"], pair["left_correct"]
    total = summary["tasks"]
    result = verdict(pair)
    if result == "ahead":
        lead = (
            f"**Adding hearth, with Chrome, to Claude Code raised correct answers from {alone} to"
            f" {added} of {total}.**"
        )
    elif result == "behind":
        lead = (
            f"**Claude Code alone answered more: {alone} of {total}, with hearth added {added}.**"
        )
    else:
        lead = f"**With hearth added and alone, Claude Code was level ({added} and {alone}).**"
    text = (
        f"{lead} Only the arm with hearth was right on {pair['left_only']} questions, only Claude"
        f" Code alone on {pair['right_only']} ({p_text(pair['p'])}, exact sign test). This is the"
        " comparison the protocol named before the draw."
    )
    only = summary["arms"].get(HEARTH_ONLY, {})
    if only.get("status") == "measured":
        text += (
            f" With hearth, and Chrome, as its only web tools, Claude Code answered"
            f" {only['correct']}."
        )
    return text


def rows_finding(summary: dict[str, Any]) -> str:
    pair = comparison(summary, PRIMARY)
    if pair is None:
        return ""
    rows = pair["rows"]
    ahead = [r for r in rows if verdict(rows[r]) == "ahead"]
    behind = [r for r in rows if verdict(rows[r]) == "behind"]
    level = [r for r in rows if verdict(rows[r]) == "none"]
    nominal = [r for r in level if rows[r]["right_correct"] > rows[r]["left_correct"]]
    names = "; ".join(lower_first(ROWS[r]) for r in ahead)
    text = f"**{ARMS[PRIMARY].label} was ahead in {len(ahead)} of {len(rows)} question groups**"
    text += f" ({names})." if ahead else "."
    if behind:
        text += " It was behind in " + "; ".join(lower_first(ROWS[r]) for r in behind) + "."
    text += f" No difference measured in the other {len(level)}"
    if nominal:
        parts = [
            f"{lower_first(ROWS[r])}, {rows[r]['left_correct']} against {rows[r]['right_correct']}"
            for r in nominal
        ]
        text += f"; Claude Code alone was nominally ahead in {len(nominal)}: " + "; ".join(parts)
    return text + "."


def denial_finding(summary: dict[str, Any]) -> str:
    denials = summary.get("permission_denials")
    if not denials or not denials["runs"]:
        return ""
    refused = " and ".join(
        f"{count} {TOOL_WORDS.get(tool, tool)}" for tool, count in denials["by_tool"].items()
    )
    without = {d["left"]: d for d in denials["without_those_runs"]}
    parts = [
        f"{without[arm]['left_only']} to {without[arm]['right_only']} for"
        f" {ARMS[arm].label} ({p_text(without[arm]['p'])})"
        for arm in (PRIMARY, HEARTH_ONLY)
        if arm in without
    ]
    return (
        f"**Claude Code's own permission check refused {refused} in {denials['runs']} runs of"
        f" Claude Code alone.** Leaving out those {denials['runs']} questions, the questions only"
        " one arm got right still split " + " and ".join(parts) + "."
    )


def repeat_finding(summary: dict[str, Any]) -> str:
    repeat = summary.get("repeat")
    if not repeat:
        return ""
    second, first = repeat["second_pass"], repeat["first_pass_same_tasks"]
    reversed_ = (second["left_only"] - second["right_only"]) * (
        first["left_only"] - first["right_only"]
    ) < 0
    # The protocol planned the second pass for a later day; it ran the same night (caveat 7).
    lead = "**A second pass, run the same night, " + ("reversed.**" if reversed_ else "held.**")
    return (
        f"{lead} On {second['n']} questions (the first 10 of each group), hearth only answered"
        f" {second['left_correct']} and Claude Code alone {second['right_correct']}; the same"
        f" questions in the first pass gave {first['left_correct']} and {first['right_correct']}."
    )


def tool_choice_finding(summary: dict[str, Any]) -> str:
    called = summary.get("hearth_called", {}).get(PRIMARY)
    pair, only = comparison(summary, PRIMARY), comparison(summary, HEARTH_ONLY)
    if not called or not pair:
        return ""
    med = pair["medians"]
    text = (
        f"**With its own tools kept, Claude Code called hearth in only {called['called']} of"
        f" {called['runs']} runs.** On questions both it and Claude Code alone got right, its"
        " median run cost"
        f" {money(med['cost_usd']['left'])} against {money(med['cost_usd']['right'])} and took"
        f" {seconds(med['seconds']['left'])} against {seconds(med['seconds']['right'])}"
    )
    if only:
        m = only["medians"]
        text += (
            f". hearth only, with Chrome, cost {money(m['cost_usd']['left'])} against"
            f" {money(m['cost_usd']['right'])} and {seconds(m['seconds']['left'])} against"
            f" {seconds(m['seconds']['right'])}"
        )
    return text + "."


def reader_finding(summary: dict[str, Any], arm: str) -> str:
    """One line for a measured reader that is not hearth, against hearth only with Chrome."""
    pair = comparison(summary, HEARTH_ONLY, arm)
    if pair is None:
        return ""
    name = ARMS[arm].label
    result = verdict(pair)
    lead = {"ahead": "hearth only was ahead", "behind": f"{name} was ahead"}.get(
        result, "no difference measured"
    )
    refused = pair["groups"]["refused"]
    m = pair["medians"]
    return (
        f"**{name}: {pair['right_correct']} of {pair['n']}, hearth only with Chrome"
        f" {pair['left_correct']}** ({lead}: only hearth right on {pair['left_only']}, only"
        f" {name} on {pair['right_only']}, {p_text(pair['p'])}). On pages that refused the"
        f" agent: {refused['right_correct']} against {refused['left_correct']}"
        f" of {refused['n']}. Where both were right,"
        f" {name}'s median run cost {money(m['cost_usd']['right'])} against"
        f" {money(m['cost_usd']['left'])}, took {seconds(m['seconds']['right'])} against"
        f" {seconds(m['seconds']['left'])} and used {tokens(m['total_tokens']['right'])} tokens"
        f" against {tokens(m['total_tokens']['left'])}."
    )
