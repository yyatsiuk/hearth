"""The README's benchmark 3 block, in plain words, built only from b3-summary.json.

Every sentence is chosen from the verdicts and the numbers, so it stays true if the data change:
"cheaper" only when the median costs are lower, "matched" only when no difference was measured.
p-values stay in docs/BENCHMARKS.md.
"""

from typing import Any

from evals.capability import b3_words
from evals.capability.b3_details import WRITEUP, headline_alt, measured, picture
from evals.capability.b3_names import GROUPS, KINDS, ROW_SHORT, setup_name
from evals.capability.b3_row_cost import cost_rows_finding
from evals.capability.b3_words import BASELINE, HEARTH_ONLY, PRIMARY, verdict

INSTALLED = "cc_hearth_installed"
# The readers other than hearth, each run as Claude Code's only web tool.
RIVALS = ("cc_playwright", "cc_tavily", "cc_pagesift", "cc_wigolo", "cc_crawl4ai")
MODEL = "Claude Sonnet 5.5, at most 5 minutes and 25 turns a question"
HOW_TO_READ = (
    "**How to read it.** The top group is Claude Code with its own web tools (WebFetch,"
    " WebSearch and the shell), alone or with hearth added. The bottom group turns those tools"
    " off and gives Claude Code one web tool, so the tools compete directly. **Chrome on** is an"
    " opt-in hearth setting that also reads pages through a Chrome profile on your Mac (signed"
    " out in this test). Under each bar, time, context and cost are each the typical (median)"
    " value per question: the seconds it took, how many tokens the model was holding when it"
    " answered, and the spend at API prices."
)


def how_to_read(summary: dict[str, Any]) -> str:
    """The fixed reading guide, plus how many runs each total leaves out."""
    missing = [
        a["per_question"]["cost_usd_missing"]
        for a in summary["arms"].values()
        if a.get("status") == "measured" and "per_question" in a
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
    return "**The largest gains, with Chrome on:** " + ", ".join(parts) + "."


def _per_question(summary: dict[str, Any], left: str, right: str) -> str:
    def both(key: str, show: Any) -> str:
        return f"{show(_stat(summary, left, key))} against {show(_stat(summary, right, key))}"

    cost = both("cost_usd", b3_words.money)
    context = both("context_tokens", b3_words.tokens)
    totals = f"{_total(summary, left)} against {_total(summary, right)}"
    gaps = [
        f"{setup_name(arm)}'s total leaves out {n} time-outs that logged no cost"
        for arm in (left, right)
        if (n := summary["arms"][arm]["per_question"]["cost_usd_missing"])
    ]
    note = f" ({'; '.join(gaps)})" if gaps else ""
    return (
        f"while a typical question cost {cost} and held {context} tokens of context; all"
        f" {summary['tasks']} questions cost {totals}{note}"
    )


def _browser_note(summary: dict[str, Any], pair: dict[str, Any], top: str) -> str:
    """Playwright drove the shared Chrome profile on the W rows (b3_plan: --extension on W).

    Once Playwright has also run in its own browser there, own_browser_bullet says this instead.
    """
    if top != "cc_playwright" or _own(summary):
        return ""
    files = pair["groups"]["files"]
    pages = summary["tasks"] - files["n"]
    name = setup_name(top)
    return (
        f" On the {pages} shop, refusing and unreadable pages, {name} drove the same signed-out"
        " Chrome profile for every page, while hearth used it only as a fallback; on the"
        f" other {files['n']} questions, where {name} used its own browser, hearth (Chrome on)"
        f" answered {files['left_correct']} and {name} {files['right_correct']}."
    )


def _own(summary: dict[str, Any]) -> dict[str, Any] | None:
    own = summary.get("playwright_own_browser", {})
    return own if own.get("status") == "measured" else None


def own_browser_bullet(summary: dict[str, Any]) -> str:
    """PROTOCOL-3 pass 3: Playwright in its own browser on the W rows, beside its main run."""
    own, pair = _own(summary), b3_words.comparison(summary, HEARTH_ONLY, "cc_playwright")
    if own is None or pair is None:
        return ""
    name = setup_name("cc_playwright")
    led = verdict(pair["groups"]["refused"]) == "behind"
    leads_alone = verdict(own["against_hearth_only"]["w"]["groups"]["refused"]) == "behind"
    lead = (
        f"**{name}'s lead on shop and refusing pages came from the Chrome profile:**"
        if led and not leads_alone
        else f"**{name} in its own browser:**"
    )
    words = {
        "ahead": "clearly behind",
        "none": "no measurable difference from",
        "behind": "clearly ahead of",
    }
    found: dict[str, list[str]] = {}
    for key, label in (
        ("hearth_only", "hearth (Chrome on, {})"),
        ("hearth_public", "hearth with Chrome off ({})"),
    ):
        both = own[f"against_{key}"]["all"]
        found.setdefault(verdict(both), []).append(label.format(both["left_correct"]))
    results = [
        f"{words[result]} {'both ' if len(labels) == 2 else ''}{' and '.join(labels)}"
        for result, labels in found.items()
    ]
    total = own["against_hearth_only"]["all"]
    return (
        f"{lead} on the {own['graded']} shop, refusing and unreadable pages, it drove the same"
        " signed-out Chrome profile as hearth's Chrome-on setting for every page, while hearth"
        f" used it only as a fallback. Run again in its own browser, its default, {name} answered"
        f" {own['correct']} of the {own['graded']} instead of {own['attached']['correct']}, and"
        f" {total['right_correct']} of {total['n']} in all: {', and '.join(results)}."
    )


def _group_exceptions(pair: dict[str, Any], hearth_name: str, rival: str) -> str:
    """A question group whose clear result differs from the overall one."""
    overall = verdict(pair)
    text = ""
    for key, group in pair.get("groups", {}).items():
        result = verdict(group)
        if result in ("none", overall):
            continue
        won, lost = (hearth_name, rival) if result == "ahead" else (rival, hearth_name)
        first, second = (
            (group["left_correct"], group["right_correct"])
            if result == "ahead"
            else (group["right_correct"], group["left_correct"])
        )
        text += (
            f" On {GROUPS[key][0].lower() + GROUPS[key][1:]}, {won} was clearly ahead of {lost}:"
            f" {first} against {second} of {group['n']}."
        )
    return text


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
    # After the rivals, so "It" above still means hearth.
    return text + _group_exceptions(pair, hearth_name, name) + _browser_note(summary, pair, top)


def _listing(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def readme_block(summary: dict[str, Any]) -> str:
    total = summary["tasks"]
    bullets = [
        own_tools_bullet(summary),
        gains_bullet(summary),
        readers_bullet(summary),
        own_browser_bullet(summary),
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
