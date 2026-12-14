"""The README's benchmark 3 block, in plain words, built only from b3-summary.json.

Every sentence is chosen from the verdicts and the numbers, so it stays true if the data change:
"cheaper" only when the medians are lower, "matched" only when no difference was measured.
p-values stay in docs/BENCHMARKS.md.
"""

from typing import Any

from evals.capability import b3_words
from evals.capability.b3_details import WRITEUP, headline_alt, measured, picture
from evals.capability.b3_names import (
    KINDS,
    POST_RESULTS_MARK,
    PRE_REGISTERED,
    ROW_SHORT,
    setup_name,
)
from evals.capability.b3_words import BASELINE, HEARTH_ONLY, PRIMARY, verdict

DASH = "\u2013"  # an en dash between the two ends of a range
INSTALLED = "cc_hearth_installed"
# The readers other than hearth, each run as Claude Code's only web tool.
RIVALS = ("cc_playwright", "cc_tavily", "cc_pagesift", "cc_wigolo", "cc_crawl4ai")
MODEL = "Claude Sonnet 5.5, at most 5 minutes and 25 turns a question"
HOW_TO_READ = (
    "**How to read it.** The top group is Claude Code with its own web tools (WebFetch,"
    " WebSearch and the shell), alone or with hearth added. The bottom group turns those tools"
    " off and gives Claude Code one web tool, so the tools compete directly. **Chrome on** is an"
    " opt-in hearth setting that also reads pages through a Chrome profile on your Mac (signed"
    " out in this test). Time, tokens and cost are medians per question."
)


def kinds_table(summary: dict[str, Any]) -> list[str]:
    sizes = summary["rows"]
    lines = ["| Kind of question | Questions |", "|---|---:|"]
    lines += [f"| {kind} | {sum(sizes[r] for r in rows)} |" for kind, rows in KINDS]
    return lines


def _span(values: list[str]) -> str:
    """'122k' to '126k' as a dash range; one value when both print the same."""
    unique = list(dict.fromkeys(values))
    return unique[0] if len(unique) == 1 else f"{min(unique)}{DASH}{max(unique)}"


def _stat(summary: dict[str, Any], arm: str, key: str) -> float | None:
    value = summary["arms"][arm]["per_question"][key]
    return float(value) if value is not None else None


def own_tools_bullet(summary: dict[str, Any]) -> str:
    """Claude Code alone against the setups that add hearth to its own tools."""
    added = [(a, b3_words.comparison(summary, a)) for a in (INSTALLED, PRIMARY)]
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
    words = {INSTALLED: "with hearth's default settings", PRIMARY: "with Chrome on"}
    parts = []
    for index, (arm, pair) in enumerate(pairs):
        count = f"{pair['left_correct']} correct" if index == 0 else str(pair["left_correct"])
        part = f"{count} {words[arm]}{_mark(arm)}"
        if verdict(pair) != "ahead":
            part += " (no measurable difference)" if verdict(pair) == "none" else " (fewer)"
        parts.append(part)
    alone = pairs[0][1]["right_correct"]
    own = [a for a, _ in pairs]
    token_span = _span([b3_words.tokens(_stat(summary, a, "total_tokens")) for a in own])
    cost_span = _span([b3_words.money(_stat(summary, a, "cost_usd")) for a in own])
    alone_tokens = b3_words.tokens(_stat(summary, BASELINE, "total_tokens"))
    return (
        f"**{lead}:** {alone} → " + " and ".join(parts) + ", at"
        f" {token_span} tokens and {cost_span} per question instead of {alone_tokens} and"
        f" {b3_words.money(alone_cost)}."
    )


def _mark(arm: str) -> str:
    return "" if arm in PRE_REGISTERED else POST_RESULTS_MARK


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
    return "**The largest gains:** " + ", ".join(parts) + "."


def _per_question(summary: dict[str, Any], left: str, right: str) -> str:
    def both(key: str, show: Any) -> str:
        return f"{show(_stat(summary, left, key))} against {show(_stat(summary, right, key))}"

    tokens = both("total_tokens", b3_words.tokens)
    return f"with {tokens} tokens and {both('cost_usd', b3_words.money)} per question"


def readers_bullet(summary: dict[str, Any]) -> str:
    """hearth as the only web tool against every rival reader."""
    rivals = sorted(
        (a for a in RIVALS if a in measured(summary)), key=lambda a: -summary["arms"][a]["correct"]
    )
    found = {a: b3_words.comparison(summary, HEARTH_ONLY, a) for a in rivals}
    pairs = {a: p for a, p in found.items() if p is not None}
    if not pairs:
        return ""
    top = next(iter(pairs))
    pair, name = pairs[top], setup_name(top)
    hearth, rival = pair["left_correct"], pair["right_correct"]
    costs = _per_question(summary, HEARTH_ONLY, top)
    lead = "**As the only web tool,"
    hearth_name = "hearth (Chrome on)"
    text = {
        "none": f"{lead} {hearth_name} matched {name}:** {hearth} against {rival} correct,"
        f" no measurable difference, {costs}.",
        "ahead": f"{lead} {hearth_name} was clearly ahead of {name}:** {hearth} against {rival}"
        f" correct, {costs}.",
        "behind": f"{lead} {name} was clearly ahead of {hearth_name}:** {rival} against {hearth}"
        f" correct, {costs}.",
    }[verdict(pair)]
    groups: dict[str, list[str]] = {"ahead": [], "none": [], "behind": []}
    for arm, other in list(pairs.items())[1:]:
        groups[verdict(other)].append(f"{setup_name(arm)} ({other['right_correct']})")
    words = {
        "ahead": "It was clearly ahead of",
        "none": "It showed no measurable difference from",
        "behind": "It was clearly behind",
    }
    for result, names in groups.items():
        if names:
            text += f" {words[result]} {_listing(names)}."
    return text


def _listing(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def readme_block(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    bullets = [own_tools_bullet(summary), gains_bullet(summary), readers_bullet(summary)]
    lines = [
        f"We gave Claude Code {total} questions whose answers web tools often miss, and graded"
        f" every answer. Every setup is the same Claude Code ({MODEL}); only its web tools"
        " change.",
        "",
        *kinds_table(summary),
        "",
        picture("benchmark3", headline_alt(summary)),
        "",
        HOW_TO_READ,
        "",
        "**What it shows**",
        *(f"- {b}" for b in bullets if b),
        "",
        f"{POST_RESULTS_MARK} Added, or run on all {total} questions, after we saw the first"
        f" results. [Full method, results for each kind of question, statistical tests and"
        f" caveats]({WRITEUP})",
    ]
    return "\n".join(lines)
