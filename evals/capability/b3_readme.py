"""The README's benchmark 3 block, in plain words, built only from b3-summary.json.

Every sentence is chosen from the verdicts and the numbers, so it stays true if the data change:
"cheaper" only when the median costs are lower, "matched" only when no difference was measured.
p-values stay in docs/BENCHMARKS.md.
"""

from typing import Any

from evals.capability import b3_words
from evals.capability.b3_card import WORDS, lowest, rivals, tools_tested
from evals.capability.b3_chart import headline_groups
from evals.capability.b3_details import WRITEUP, headline_alt, measured, picture
from evals.capability.b3_names import GROUPS, KINDS, ROW_SHORT, setup_name
from evals.capability.b3_row_cost import cost_rows_finding
from evals.capability.b3_words import (
    BASELINE,
    HEARTH_PUBLIC,
    shown,
    verdict,
)

INSTALLED = "cc_hearth_installed"
MODEL = "Claude Sonnet 5.5, at most 5 minutes and 25 turns a question"
HOW_TO_READ = (
    "**How to read it.** The top group is Claude Code with its own web tools (WebFetch,"
    " WebSearch and the shell), alone or with hearth added. The bottom group turns those tools"
    " off and gives Claude Code just one web tool, to show how each does on its own. Every"
    " setup runs at its defaults; the method page also has setups that read through a Chrome"
    " profile on your Mac. Under each bar, time, context and cost are each the typical (median)"
    " value per question: the seconds it took, how many tokens the model was holding when it"
    " answered, and the spend at API prices."
)


def how_to_read(summary: dict[str, Any]) -> str:
    """The fixed reading guide, plus how many runs each total leaves out."""
    # Only the setups the chart shows; a hidden setup's time-outs say nothing about these totals.
    missing = [
        shown(summary, arm)["per_question"]["cost_usd_missing"]
        for _, group in headline_groups(summary)
        for arm in group
    ]
    worst = max(missing, default=0)
    if not worst:
        return HOW_TO_READ
    return (
        HOW_TO_READ + f" Totals leave out runs that hit the time limit without logging a cost:"
        f" at most {worst} of {summary['tasks']} per setup."
    )


def kinds_table(summary: dict[str, Any]) -> list[str]:
    sizes = summary["rows"]
    lines = ["| Kind of question | Questions |", "|---|---:|"]
    lines += [f"| {kind} | {sum(sizes[r] for r in rows)} |" for kind, rows in KINDS]
    return lines


def _stat(summary: dict[str, Any], arm: str, key: str) -> float | None:
    value = shown(summary, arm)["per_question"][key]
    return float(value) if value is not None else None


def own_tools_bullet(summary: dict[str, Any]) -> str:
    """Claude Code alone against the setups that add hearth to its own tools."""
    added = [(a, b3_words.comparison(summary, a)) for a in (INSTALLED,)]
    pairs = [(a, p) for a, p in added if a in measured(summary) and p is not None]
    if not pairs:
        return ""
    results = {verdict(p) for _, p in pairs}
    lead = {
        frozenset({"ahead"}): "Adding hearth made Claude Code right more often",
        frozenset({"none"}): "Adding hearth made no measurable difference to correct answers",
        frozenset({"behind"}): "Adding hearth made Claude Code right less often",
    }.get(frozenset(results), "Adding hearth changed how often Claude Code was right")
    alone_cost = _stat(summary, BASELINE, "cost_usd")
    costs = [_stat(summary, a, "cost_usd") for a, _ in pairs]
    if alone_cost is not None and all(c is not None and c < alone_cost for c in costs):
        lead += " and cheaper to run"
    elif alone_cost is not None and all(c is not None and c > alone_cost for c in costs):
        lead += ", but dearer to run"
    words = {INSTALLED: "with hearth's default settings"}
    parts = []
    for index, (arm, pair) in enumerate(pairs):
        count = f"{pair['left_correct']} correct" if index == 0 else str(pair["left_correct"])
        part = f"{count} {words[arm]}"
        if verdict(pair) != "ahead":
            part += " (no measurable difference)" if verdict(pair) == "none" else " (fewer)"
        parts.append(part)
    alone = pairs[0][1]["right_correct"]
    # No token claim here: Claude Code's own instructions dominate the context of all three.
    spent = " and ".join(dict.fromkeys(b3_words.money(c) for c in costs))
    totals = " / ".join(_total(summary, a) for a, _ in pairs)
    return (
        f"**{lead}:** {alone} → " + " and ".join(parts) + f", costing {spent} per question"
        f" instead of {b3_words.money(alone_cost)}, and {totals} instead of"
        f" {_total(summary, BASELINE)} for all {summary['tasks']} questions."
    )


def _total(summary: dict[str, Any], arm: str) -> str:
    return f"${_stat(summary, arm, 'cost_usd_total') or 0:.2f}"


def gains_bullet(summary: dict[str, Any]) -> str:
    pair = b3_words.comparison(summary, INSTALLED)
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
    return "**The largest gains:** " + ", ".join(parts) + "."


def _against_hearth(pairs: dict[str, dict[str, Any]]) -> str:
    """A question group where a similar tool was clearly ahead of hearth."""
    text = ""
    for arm, pair in pairs.items():
        if verdict(pair) == "behind":
            continue  # already said in the lead
        for key, group in pair.get("groups", {}).items():
            if verdict(group) != "behind":
                continue
            text += (
                f" On {GROUPS[key][0].lower() + GROUPS[key][1:]}, {setup_name(arm)} was clearly"
                f" ahead of hearth: {group['right_correct']} against {group['left_correct']} of"
                f" {group['n']}."
            )
    return text


def readers_bullet(summary: dict[str, Any]) -> str:
    """hearth used on its own, beside the similar tools: not a contest, and never hiding a loss."""
    if HEARTH_PUBLIC not in measured(summary):
        return ""
    found = {arm: b3_words.comparison(summary, HEARTH_PUBLIC, arm) for arm in rivals(summary)}
    scores = {arm: int(shown(summary, arm)["correct"]) for arm, p in found.items() if p}
    pairs = {
        arm: pair
        for arm in sorted(scores, key=lambda arm: -scores[arm])
        if (pair := found[arm]) is not None
    }
    if not pairs:
        return ""
    by: dict[str, list[str]] = {"ahead": [], "none": [], "behind": []}
    for arm, pair in pairs.items():
        by[verdict(pair)].append(setup_name(arm))
    low, high = min(scores.values()), max(scores.values())
    span = str(high) if low == high else f"{low} to {high}"
    tools = (
        "a similar tool"
        if len(pairs) == 1
        else f"{WORDS.get(len(pairs), len(pairs))} similar tools"
    )
    named = _listing([f"{setup_name(arm)} {scores[arm]}" for arm in pairs])
    lead = (
        f"**As Claude Code's only web tool, hearth was clearly behind {_listing(by['behind'])}:**"
        if by["behind"]
        else "**As Claude Code's only web tool, hearth held its own:**"
    )
    text = (
        f"{lead} it got {shown(summary, HEARTH_PUBLIC)['correct']} of {summary['tasks']} right,"
        f" against {span} for {tools} ({named})."
    )
    if by["ahead"] and len(by["ahead"]) == len(pairs):
        text += " On this benchmark it was clearly ahead of " + (
            "it." if len(pairs) == 1 else "each one."
        )
    else:
        parts = [
            f"it {words} {_listing(by[key])}"
            for key, words in (
                ("ahead", "was clearly ahead of"),
                ("none", "showed no measurable difference from"),
            )
            if by[key]
        ]
        if parts:
            text += " On this benchmark " + "; ".join(parts) + "."
    claims = lowest(summary)
    if claims:
        text += (
            f" It also had {' and '.join(claims)} of the {tools_tested(summary)} web tools tested."
        )
    return text + _against_hearth(pairs)


def _listing(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def readme_block(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    bullets = [
        own_tools_bullet(summary),
        gains_bullet(summary),
        readers_bullet(summary),
        cost_rows_finding(summary),
    ]
    lines = [
        f"We gave Claude Code {total} questions whose answers web tools often miss, and graded"
        f" every answer. Every setup is the same Claude Code ({MODEL}); only its web tools"
        " change.",
        "",
        *kinds_table(summary),
        "",
        picture("benchmark3", headline_alt(summary)),
        "",
        how_to_read(summary),
        "",
        "**What it shows**",
        *(f"- {b}" for b in bullets if b),
        "",
        f"[Full method, results for each kind of question, statistical tests and caveats]"
        f"({WRITEUP})",
    ]
    return "\n".join(lines)
