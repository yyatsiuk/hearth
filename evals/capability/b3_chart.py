"""Draw benchmark 3's README charts from the counts in b3-summary.json.

The style follows evals/neutral/readme_chart.py: thin bars, direct labels, one light and one dark
file. Colours are the first three slots of the dataviz reference palette (blue, orange, aqua),
which pass its all-pairs colour-blind check in both modes; orange is hearth.
"""

from html import escape
from typing import Any, NamedTuple

from evals.capability.b3_names import ARMS, GROUPS, ROWS, SHOWN_READERS, setup_name
from evals.capability.b3_words import PLAYWRIGHT, per_question_text, shown, shown_playwright

WIDTH = 560
INSET = 4
FONT = "system-ui, sans-serif"


class Theme(NamedTuple):
    ink: str
    muted: str
    alone: str
    hearth: str
    other: str


THEMES = {
    "light": Theme("#24292f", "#57606a", "#257de0", "#EA580C", "#00b894"),
    "dark": Theme("#f0f6fc", "#8b949e", "#338ced", "#EA580C", "#00a888"),
}


def text(x: float, y: float, value: str, *, size: int = 15, **attrs: str) -> str:
    extra = "".join(f' {k.replace("_", "-")}="{v}"' for k, v in attrs.items())
    return f'<text x="{x:.0f}" y="{y:.0f}" font-size="{size}"{extra}>{escape(value)}</text>'


def bar(x: float, y: float, width: float, height: int, colour: str) -> str:
    return (
        f'<rect x="{x:.2f}" y="{y:.0f}" width="{max(width, 0.0):.2f}" height="{height}" '
        f'rx="2" fill="{colour}"/>'
    )


def document(title: str, desc: str, height: int, ink: str, items: list[str]) -> str:
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}"',
            f'     viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title desc">',
            f'  <title id="title">{escape(title)}</title>',
            f'  <desc id="desc">{escape(desc)}</desc>',
            f'  <g font-family="{FONT}" fill="{ink}">',
            *(f"    {item}" for item in items),
            "  </g>",
            "</svg>",
            "",
        ]
    )


def axis(
    theme: Theme, y: float, left: float, span: float, ticks: list[tuple[float, str]]
) -> list[str]:
    items = [
        f'<line x1="{left:.2f}" y1="{y:.0f}" x2="{left + span:.2f}" y2="{y:.0f}" '
        f'stroke="{theme.muted}" stroke-width="1"/>'
    ]
    for index, (share, name) in enumerate(ticks):
        x = left + span * share
        anchor = "start" if index == 0 else "end" if index == len(ticks) - 1 else "middle"
        items.append(
            f'<line x1="{x:.2f}" y1="{y:.0f}" x2="{x:.2f}" y2="{y + 4:.0f}" '
            f'stroke="{theme.muted}" stroke-width="1"/>'
        )
        items.append(text(x, y + 18, name, size=12, fill=theme.muted, text_anchor=anchor))
    return items


def colour(theme: Theme, arm: str) -> str:
    return {"alone": theme.alone, "hearth": theme.hearth}.get(ARMS[arm].kind, theme.other)


# Defaults only (owner, 2026-12-14): Chrome on reads through a Chrome profile people must set up,
# so the summary leaves it out; the method page keeps it with every other setup.
OWN_ORDER = ("cc_default", "cc_hearth_installed")
HEADLINE_GROUPS = (
    ("Claude Code with its own web tools", ""),
    ("One web tool only", "Claude Code's own web tools and shell off"),
)


def headline_groups(summary: dict[str, Any]) -> list[tuple[tuple[str, str], list[str]]]:
    arms = summary["arms"]
    done = [a for a, v in arms.items() if v["status"] == "measured"]
    own = [a for a in OWN_ORDER if a in done]
    playwright = shown_playwright(summary)
    readers = [playwright if a == PLAYWRIGHT else a for a in SHOWN_READERS if a in done]
    readers.sort(key=lambda a: -int(shown(summary, a)["correct"]))
    return [
        (head, group) for head, group in zip(HEADLINE_GROUPS, (own, readers), strict=True) if group
    ]


def headline(summary: dict[str, Any], theme: Theme) -> str:
    """Correct answers out of 360 per measured setup, in two groups, with each setup's medians.

    Sizes are set for the README's 560 px image shown 390 px wide on a phone (about 0.7x).
    """
    total = int(summary["tasks"])
    span = WIDTH - 2 * INSET - 104
    items: list[str] = []
    desc = []
    y = 0
    for (head, sub), group in headline_groups(summary):
        y += 24
        items.append(text(INSET, y, head, size=19, font_weight="650"))
        if sub:
            y += 22
            items.append(text(INSET, y, sub, size=16, fill=theme.muted))
        y += 12
        for arm in group:
            counts = shown(summary, arm)
            stats = per_question_text(counts["per_question"])
            y += 26
            items.append(text(INSET, y, setup_name(arm), size=18))
            items.append(
                bar(INSET, y + 9, span * counts["correct"] / total, 12, colour(theme, arm))
            )
            items.append(
                text(
                    WIDTH - INSET,
                    y + 21,
                    f"{counts['correct']} of {total}",
                    size=17,
                    font_weight="650",
                    text_anchor="end",
                )
            )
            items.append(text(INSET, y + 44, stats, size=16, fill=theme.muted))
            desc.append(f"{setup_name(arm)}: {counts['correct']} of {total} correct, {stats}")
            y += 50
        y += 8
    quarter = total // 4
    ticks = [(i / 4, f"{i * quarter}") for i in range(5)]
    items.extend(axis(theme, y + 4, INSET, span, ticks))
    title = f"Correct answers out of {total}, with median time, context and cost per question"
    return document(title, ". ".join(desc) + ".", int(y + 32), theme.ink, items)


def by_row(summary: dict[str, Any], theme: Theme, left: str, right: str) -> str:
    """Per question group, two thin bars Claude Code alone and one hearth arm."""
    arms = summary["arms"]
    numbers_at = WIDTH - INSET
    span = WIDTH - 2 * INSET - 74
    items = []
    for x, arm in ((INSET, left), (INSET + 200, right)):
        items.append(bar(x, 9, 12, 12, colour(theme, arm)))
        items.append(text(x + 18, 20, setup_name(arm), size=14))
    y = 52
    desc = []
    for group, rows in summary["groups"].items():
        items.append(text(INSET, y, GROUPS[group], size=15, font_weight="650"))
        y += 26
        for row in rows:
            items.append(text(INSET, y, ROWS[row], size=14))
            for offset, arm in ((7, left), (21, right)):
                counts = arms[arm]["rows"][row]
                share = counts["correct"] / counts["graded"]
                items.append(bar(INSET, y + offset, span * share, 9, colour(theme, arm)))
                items.append(
                    text(
                        numbers_at,
                        y + offset + 9,
                        f"{counts['correct']} of {counts['graded']}",
                        size=12,
                        text_anchor="end",
                    )
                )
            pair = [arms[a]["rows"][row]["correct"] for a in (left, right)]
            desc.append(
                f"{ROWS[row]}: {pair[0]} and {pair[1]} of {arms[left]['rows'][row]['graded']}"
            )
            y += 52
        y += 8
    ticks = [(i / 4, f"{25 * i}%") for i in range(5)]
    items.extend(axis(theme, y - 18, INSET, span, ticks))
    title = f"Correct share per question group: {setup_name(left)} and {setup_name(right)}"
    return document(title, ". ".join(desc), int(y + 8), theme.ink, items)
