"""Sentences and table cells for benchmark 3, built only from the counts in b3-summary.json."""

from typing import Any

from evals.capability.b3_names import ROWS, setup_name

PRIMARY = "cc_hearth_added"
HEARTH_ONLY = "cc_hearth3"
HEARTH_PUBLIC = "cc_hearth_public"
BASELINE = "cc_default"
PLAYWRIGHT, DEFAULT_PLAYWRIGHT = "cc_playwright", "cc_playwright_default"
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


DOT = "\u00b7"  # a middle dot between the three medians


def per_question_text(stats: dict[str, Any]) -> str:
    """Median time, context and cost per question, as under each chart bar."""
    parts = (
        seconds(stats["seconds"]),
        f"{tokens(stats['context_tokens'])} tokens in context",
        money(stats["cost_usd"]),
    )
    return f" {DOT} ".join(parts) + " per question"


def own_browser(summary: dict[str, Any]) -> dict[str, Any] | None:
    """PROTOCOL-3 pass 3, once all of it is graded (b3_summary.own_browser)."""
    own = summary.get("playwright_own_browser", {})
    return own if own.get("status") == "measured" else None


def shown_playwright(summary: dict[str, Any]) -> str:
    """Playwright as people get it: its own browser everywhere, once pass 3 exists."""
    return DEFAULT_PLAYWRIGHT if own_browser(summary) else PLAYWRIGHT


def shown(summary: dict[str, Any], arm: str) -> dict[str, Any]:
    """A setup's counts; Playwright's default combines pass 1 on R and T with pass 3 on W."""
    own = own_browser(summary)
    if arm == DEFAULT_PLAYWRIGHT and own is not None:
        return dict(own["shipped"])
    return dict(summary["arms"][arm])


def comparison(summary: dict[str, Any], left: str, right: str = BASELINE) -> dict[str, Any] | None:
    for key in ("against_claude_code_alone", "against_hearth_only", "against_hearth_public"):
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
            f"**Adding hearth (Chrome on) to Claude Code raised correct answers from {alone} to"
            f" {added} of {total}.**"
        )
    elif result == "behind":
        lead = (
            f"**Claude Code alone answered more: {alone} of {total}, with hearth added {added}.**"
        )
    else:
        lead = f"**With hearth added and alone, Claude Code was level ({added} and {alone}).**"
    text = (
        f"{lead} Only the setup with hearth was right on {pair['left_only']} questions, only"
        f" Claude Code alone on {pair['right_only']} ({p_text(pair['p'])}, exact sign test). This"
        " is the comparison the protocol named before the draw."
    )
    only = summary["arms"].get(HEARTH_ONLY, {})
    if only.get("status") == "measured":
        text += (
            f" As {setup_name(HEARTH_ONLY)}, with hearth as its only web tool, Claude Code"
            f" answered {only['correct']}."
        )
    return text


def split_rows(pair: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    rows = pair["rows"]
    ahead = sorted(
        (r for r in rows if verdict(rows[r]) == "ahead"),
        key=lambda r: rows[r]["right_correct"] - rows[r]["left_correct"],
    )
    behind = [r for r in rows if verdict(rows[r]) == "behind"]
    level = [r for r in rows if verdict(rows[r]) == "none"]
    return ahead, behind, level


def installed_finding(summary: dict[str, Any]) -> str:
    """hearth as a user gets it by default (Chrome not connected), added to Claude Code."""
    pair = comparison(summary, "cc_hearth_installed")
    if pair is None or verdict(pair) != "ahead":
        return ""
    return (
        f"**{setup_name('cc_hearth_installed')}, with hearth's default settings (Chrome off),"
        f" also helped: {pair['right_correct']} to"
        f" {pair['left_correct']} of {pair['n']}** with Claude Code's own tools kept (only the"
        f" setup with hearth right on {pair['left_only']}, only Claude Code alone on"
        f" {pair['right_only']}, {p_text(pair['p'])}). This setup was added after"
        " the first results were seen."
    )


def gains_finding(summary: dict[str, Any]) -> str:
    pair = comparison(summary, PRIMARY)
    if pair is None:
        return ""
    ahead, _, _ = split_rows(pair)
    if not ahead:
        return ""
    rows = pair["rows"]
    parts = [
        f"{lower_first(ROWS[r])}, from {rows[r]['right_correct']} to {rows[r]['left_correct']}"
        f" of {rows[r]['n']}"
        for r in ahead
    ]
    return (
        f"**Where hearth made the difference, with Chrome on ({len(ahead)} of {len(rows)} question"
        f" groups):** " + "; ".join(parts) + "."
    )


def failure_finding(summary: dict[str, Any]) -> str:
    """How Claude Code alone failed on the questions only the hearth setup got right."""
    pair = comparison(summary, PRIMARY)
    if pair is None or not pair["left_only"]:
        return ""
    missed = pair["right_when_left_only"]
    return (
        f"**Claude Code alone mostly came back empty-handed.** On the {pair['left_only']}"
        f" questions only the hearth setup got right, Claude Code alone gave no answer on"
        f" {missed['NO ANSWER']} and a wrong answer on {missed['WRONG']}."
    )


def level_finding(summary: dict[str, Any]) -> str:
    pair = comparison(summary, PRIMARY)
    if pair is None:
        return ""
    rows = pair["rows"]
    _, behind, level = split_rows(pair)
    text = f"**No difference measured in the other {len(level)} groups**"
    nominal = [r for r in level if rows[r]["right_correct"] > rows[r]["left_correct"]]
    if nominal:
        parts = [
            # Claude Code alone is the subject of the sentence, so its count comes first.
            f"{lower_first(ROWS[r])}, {rows[r]['right_correct']} against"
            f" {rows[r]['left_correct']} with hearth"
            for r in nominal
        ]
        text += f"; Claude Code alone was nominally ahead in {len(nominal)}: " + "; ".join(parts)
    text += "."
    if behind:
        text += " Claude Code alone was ahead in " + "; ".join(lower_first(ROWS[r]) for r in behind)
        text += "."
    return text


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
        f" {setup_name(arm)} ({p_text(without[arm]['p'])})"
        for arm in (PRIMARY, HEARTH_ONLY)
        if arm in without
    ]
    return (
        f"**Claude Code's own permission check refused {refused} in {denials['runs']} runs of"
        f" Claude Code alone.** Leaving out those {denials['runs']} questions, the questions only"
        " one setup got right still split " + " and ".join(parts) + "."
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
        f"{lead} On {second['n']} questions (the first 10 of each group), {setup_name(HEARTH_ONLY)}"
        " answered"
        f" {second['left_correct']} and Claude Code alone {second['right_correct']}; the same"
        f" questions in the first pass gave {first['left_correct']} and {first['right_correct']}."
    )


def cost_finding(summary: dict[str, Any]) -> str:
    called = summary.get("hearth_called", {}).get(PRIMARY)
    pair, only = comparison(summary, PRIMARY), comparison(summary, HEARTH_ONLY)
    if not called or not pair:
        return ""
    med = pair["medians"]
    text = (
        f"**With its own tools kept, Claude Code called hearth in only {called['called']} of"
        f" {called['runs']} runs.** On questions both it and Claude Code alone got right, its"
        f" median run cost {money(med['cost_usd']['left'])} against"
        f" {money(med['cost_usd']['right'])} and took {seconds(med['seconds']['left'])} against"
        f" {seconds(med['seconds']['right'])}"
    )
    if only:
        m = only["medians"]
        text += (
            f". {setup_name(HEARTH_ONLY)} cost {money(m['cost_usd']['left'])} against"
            f" {money(m['cost_usd']['right'])} and took {seconds(m['seconds']['left'])} against"
            f" {seconds(m['seconds']['right'])}, but part of that saving comes from its shorter"
            " tool list (Read plus hearth), so the like-for-like figures are the first ones"
        )
    return text + "."


def reader_finding(summary: dict[str, Any], arm: str) -> str:
    """One line for a measured reader that is not hearth, against hearth only, Chrome on."""
    pair = comparison(summary, HEARTH_ONLY, arm)
    if pair is None:
        return ""
    name = setup_name(arm)
    result = verdict(pair)
    lead = {"ahead": f"{setup_name(HEARTH_ONLY)} was ahead", "behind": f"{name} was ahead"}.get(
        result, "no difference measured"
    )
    refused = pair["groups"]["refused"]
    text = (
        f"**{name}: {pair['right_correct']} of {pair['n']}, {setup_name(HEARTH_ONLY)}"
        f" {pair['left_correct']}** ({lead}: only hearth right on {pair['left_only']}, only"
        f" {name} on {pair['right_only']}, {p_text(pair['p'])}). On shop pages and pages that"
        f" refuse automated readers: {refused['right_correct']} against {refused['left_correct']}"
        f" of {refused['n']}."
    )
    extra = stealth_sentence(summary, arm) or own_browser_sentence(summary, arm)
    return f"{text} {extra}" if extra else text


def own_browser_sentence(summary: dict[str, Any], arm: str = "cc_playwright") -> str:
    """PROTOCOL-3 pass 3: Playwright in its own browser on the shop, refusing, unreadable pages."""
    own = summary.get("playwright_own_browser", {})
    if arm != "cc_playwright" or own.get("status") != "measured":
        return ""
    name = setup_name(arm)
    parts = []
    for key, other in (("hearth_only", HEARTH_ONLY), ("hearth_public", "cc_hearth_public")):
        pair = own[f"against_{key}"]["all"]
        parts.append(
            f"{pair['left_correct']} for {setup_name(other)} (only hearth right on"
            f" {pair['left_only']}, only {name} on {pair['right_only']}, {p_text(pair['p'])})"
        )
    total = own["against_hearth_only"]["all"]
    return (
        f"Run again in its own browser, its default, on the {own['graded']} shop, refusing and"
        f" unreadable pages after the results (2026-12-14), it answered {own['correct']} of"
        f" {own['graded']} there instead of {own['attached']['correct']}, and"
        f" {total['right_correct']} of {total['n']} in all, against {parts[0]} and {parts[1]}."
    )


def stealth_sentence(summary: dict[str, Any], arm: str = "cc_crawl4ai") -> str:
    """PROTOCOL-3 rule 9: Crawl4AI's result without the runs where the agent turned on stealth."""
    counts = summary["arms"].get(arm, {})
    stealth = counts.get("stealth") if counts.get("status") == "measured" else None
    if not stealth or not stealth["flagged"]:
        return ""
    plain = stealth["without_flagged"]
    return (
        f"In {stealth['flagged']} of its {counts['graded']} runs the agent switched on"
        f" Crawl4AI's per-call stealth option; without those runs it answered"
        f" {plain['correct']} of {plain['graded']}."
    )
