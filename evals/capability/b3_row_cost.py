"""Where hearth only and Playwright MCP, each at its default, differ in typical cost, row by row.

Built from each row's median cost per question, so the sentence follows the data: a row is
named only when one setup's median is at least FACTOR times the other's.
"""

from typing import Any

from evals.capability.b3_names import ROW_BRIEF, setup_name
from evals.capability.b3_words import DEFAULT_PLAYWRIGHT, HEARTH_PUBLIC, shown, shown_playwright

FACTOR = 2.0  # "costs more" only when one typical cost is at least twice the other
TIMES = "\u00d7"  # the multiplication sign


def _measured(summary: dict[str, Any], arm: str) -> bool:
    return bool(summary["arms"].get(arm, {}).get("status") == "measured")


def _pair(summary: dict[str, Any]) -> tuple[str, str] | None:
    """hearth with its default settings and Playwright as shipped (its own browser)."""
    if not (_measured(summary, HEARTH_PUBLIC) and _measured(summary, "cc_playwright")):
        return None
    return HEARTH_PUBLIC, shown_playwright(summary)


def cost_ratios(summary: dict[str, Any]) -> dict[str, float]:
    """Rival median cost over hearth's, per row where both logged a cost."""
    pair = _pair(summary)
    if pair is None:
        return {}
    hearth, rival = (shown(summary, a)["row_medians"] for a in pair)
    ratios: dict[str, float] = {}
    for row in hearth:
        mine, theirs = hearth[row]["cost_usd"], rival[row]["cost_usd"]
        if mine and theirs:
            ratios[row] = theirs / mine
    return ratios


def split(ratios: dict[str, float]) -> tuple[list[str], list[str], list[str]]:
    """(rows where the rival cost at least FACTOR times more, where hearth did, the rest)."""
    rival_more = [r for r, x in ratios.items() if x >= FACTOR]
    hearth_more = [r for r, x in ratios.items() if 1 / x >= FACTOR]
    same = [r for r in ratios if r not in rival_more and r not in hearth_more]
    return rival_more, hearth_more, same


def _listing(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _rows(rows: list[str], ratio: dict[str, float]) -> str:
    return _listing([f"{ROW_BRIEF[r]} ({ratio[r]:.1f}{TIMES})" for r in rows])


def cost_rows_finding(summary: dict[str, Any]) -> str:
    pair = _pair(summary)
    ratios = cost_ratios(summary)
    if pair is None or not ratios:
        return ""
    rival_more, hearth_more, same = split(ratios)
    rival = setup_name(pair[1]).removesuffix(" MCP")
    clauses = []
    if rival_more:
        clauses.append(f"{rival} cost more on {_rows(rival_more, ratios)}")
    if hearth_more:
        inverse = {r: 1 / x for r, x in ratios.items()}
        clauses.append(f"hearth cost more on {_rows(hearth_more, inverse)}")
    under = f"the gap was under {FACTOR:.0f}{TIMES}"
    if not clauses:
        body = f"{under} on every kind"
    else:
        # "About the same" overstated a 1.6x gap; say what the threshold says.
        body = ", and ".join(clauses) + (f"; on the remaining kinds {under}" if same else "")
    if body.startswith(("the ", "on ")):  # keep "hearth" lower case, as the product writes it
        body = body[0].upper() + body[1:]
    return (
        f"**Where the cost differs:** {body}. Figures compare the typical"
        " cost per question of each kind."
    )


def row_cost_table(summary: dict[str, Any]) -> list[str]:
    """Median cost and seconds per question in each row, for the two setups."""
    pair = _pair(summary)
    if pair is None:
        return []
    hearth, rival = (shown(summary, a)["row_medians"] for a in pair)
    ratios = cost_ratios(summary)
    h, r = setup_name(pair[0]), setup_name(pair[1])
    lines = [
        f"| Row | {h}: median cost | {r}: median cost | {r} / {h} | {h}: median time"
        f" | {r}: median time |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in hearth:
        ratio = f"{ratios[row]:.1f}{TIMES}" if row in ratios else "n/a"
        lines.append(
            f"| {ROW_BRIEF[row]} | {_money(hearth[row]['cost_usd'])}"
            f" | {_money(rival[row]['cost_usd'])} | {ratio} | {_secs(hearth[row]['seconds'])}"
            f" | {_secs(rival[row]['seconds'])} |"
        )
    note = (
        "Medians over each row's runs that logged a cost"
        + (
            " (Playwright MCP in its own browser: pass 1, and pass 3 on shop, refusing and"
            " unreadable pages)"
            if pair[1] == DEFAULT_PLAYWRIGHT
            else ""
        )
        + f"; a row is named in the finding when one setup's median is at least"
        f" {FACTOR:.0f}{TIMES} the other's."
    )
    return [*lines, "", note]


def _money(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.3f}"


def _secs(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"
