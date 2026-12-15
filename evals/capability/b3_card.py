"""The README's results card: three headline numbers from b3-summary.json, on one dark panel.

A dark panel reads well on light and dark pages, so the card needs no theme pair. It has a wide
layout and a narrow one for phones; the README's <picture> picks one by screen width. Every
title is chosen from the paired verdicts and the medians, so the card stays true if the data
change: "Right more often" only when the difference is significant, "lowest" only when strictly
lowest.
"""

from html import escape
from typing import Any, NamedTuple

from evals.capability.b3_chart import FONT, THEMES, bar, text
from evals.capability.b3_details import measured
from evals.capability.b3_names import SHOWN_READERS, setup_name
from evals.capability.b3_words import (
    BASELINE,
    HEARTH_PUBLIC,
    PLAYWRIGHT,
    comparison,
    money,
    shown,
    shown_playwright,
    tokens,
    verdict,
)

INSTALLED = "cc_hearth_installed"
DARK = THEMES["dark"]
EN_DASH = "\u2013"  # a range, as in 186\u2013252
PANEL, EDGE, LINK, TRACK = "#161b22", "#30363d", "#4493f8", "#272e38"


class Bar(NamedTuple):
    label: str
    value: float
    printed: str
    colour: str
    start: float = 0.0  # above 0, a range from start to value


WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}


class Tile(NamedTuple):
    title: str
    big: str
    bars: tuple[Bar, Bar]
    scale: float  # what a full-width bar stands for
    caption: str


class Layout(NamedTuple):
    width: int
    columns: int  # tiles side by side
    title: int  # font sizes
    big: int
    label: int
    small: int
    wrap: int  # characters per footer line


WIDE = Layout(width=880, columns=3, title=17, big=40, label=13, small=13, wrap=130)
NARROW = Layout(width=400, columns=1, title=19, big=36, label=15, small=15, wrap=46)


def _cost(summary: dict[str, Any], arm: str) -> float | None:
    value = shown(summary, arm)["per_question"]["cost_usd"]
    return float(value) if value is not None else None


def accuracy_tile(summary: dict[str, Any]) -> Tile | None:
    pair = comparison(summary, INSTALLED)
    if pair is None:
        return None
    alone, added, total = pair["right_correct"], pair["left_correct"], summary["tasks"]
    title = {"ahead": "Right more often", "none": "Right as often", "behind": "Right less often"}
    bars = (
        Bar(setup_name(BASELINE), alone, str(alone), DARK.alone),
        Bar(setup_name(INSTALLED), added, str(added), DARK.hearth),
    )
    return Tile(title[verdict(pair)], str(added), bars, total, f"correct answers out of {total}")


def cost_tile(summary: dict[str, Any]) -> Tile | None:
    alone, added = _cost(summary, BASELINE), _cost(summary, INSTALLED)
    if alone is None or added is None:
        return None
    if money(alone) == money(added):
        title = "Same cost to run"
    else:
        title = "Cheaper to run" if added < alone else "Dearer to run"
    bars = (
        Bar(setup_name(BASELINE), alone, money(alone), DARK.alone),
        Bar(setup_name(INSTALLED), added, money(added), DARK.hearth),
    )
    return Tile(title, money(added), bars, max(alone, added), "typical cost per question")


def rivals(summary: dict[str, Any]) -> list[str]:
    """The similar tools shown beside hearth, each Claude Code's only web tool."""
    done = measured(summary)
    playwright = shown_playwright(summary)
    return [
        playwright if arm == PLAYWRIGHT else arm
        for arm in SHOWN_READERS
        if arm != HEARTH_PUBLIC and arm in done
    ]


def reader_tile(summary: dict[str, Any]) -> Tile | None:
    """hearth as Claude Code's only web tool, beside the range of the similar tools.

    Not a contest: the title says hearth holds its own only while no tool is clearly ahead.
    """
    others = rivals(summary)
    pairs = [comparison(summary, HEARTH_PUBLIC, arm) for arm in others]
    if not others or HEARTH_PUBLIC not in measured(summary) or None in pairs:
        return None
    hearth = shown(summary, HEARTH_PUBLIC)["correct"]
    scores = sorted(int(shown(summary, arm)["correct"]) for arm in others)
    behind = any(pair is not None and verdict(pair) == "behind" for pair in pairs)
    title = "As the only web tool" if behind else "Holds its own"
    count = len(others)
    low, high = scores[0], scores[-1]
    field = Bar(
        f"{count} similar tool{'s' * (count > 1)}",
        high,
        f"{low}{EN_DASH}{high}" if low != high else str(high),
        DARK.other,
        start=low if low != high else 0.0,
    )
    bars = (Bar(setup_name(HEARTH_PUBLIC), hearth, str(hearth), DARK.hearth), field)
    caption = f"correct out of {summary['tasks']}, each tool alone"
    return Tile(title, str(hearth), bars, summary["tasks"], caption)


def lowest(summary: dict[str, Any]) -> list[str]:
    """What hearth, used on its own, is strictly lowest on among the one-tool setups."""
    arms = [HEARTH_PUBLIC, *rivals(summary)]
    if len(arms) < 2 or HEARTH_PUBLIC not in measured(summary):
        return []
    claims = []
    for key, words, show in (
        ("cost_usd", "the lowest typical cost", money),
        ("context_tokens", "the least context", tokens),
    ):
        values = {arm: shown(summary, arm)["per_question"][key] for arm in arms}
        mine = values[HEARTH_PUBLIC]
        others = [v for arm, v in values.items() if arm != HEARTH_PUBLIC]
        if mine is not None and None not in others and all(mine < v for v in others):
            unit = " tokens" if key == "context_tokens" else ""
            claims.append(f"{words} ({show(mine)}{unit})")
    return claims


def tools_tested(summary: dict[str, Any]) -> str:
    count = 1 + len(rivals(summary))
    return WORDS.get(count, str(count))


def footer(summary: dict[str, Any]) -> str:
    """The one-tool setups' cost and context, said only where hearth is strictly lowest."""
    claims = lowest(summary)
    if not claims:
        return ""
    return (
        f"Used on its own, hearth also had {' and '.join(claims)} of the"
        f" {tools_tested(summary)} web tools tested."
    )


def _lines(words: str, width: int) -> list[str]:
    out: list[str] = []
    for word in words.split():
        if out and len(out[-1]) + 1 + len(word) <= width:
            out[-1] += f" {word}"
        else:
            out.append(word)
    return out


def draw_tile(tile: Tile, x: float, y: float, width: float, lay: Layout) -> list[str]:
    """One tile; in the narrow layout the big number sits right of the title."""
    inline = lay.columns == 1
    items = [text(x, y + 20, tile.title, size=lay.title, font_weight="650")]
    big_y, big_x = (y + 22, x + width) if inline else (y + 66, x)
    anchor = {"text_anchor": "end"} if inline else {}
    items.append(text(big_x, big_y, tile.big, size=lay.big, font_weight="700", **anchor))
    label_y = y + (54 if inline else 94)
    for item in tile.bars:
        items.append(text(x, label_y, item.label, size=lay.label, fill=DARK.muted))
        items.append(
            text(
                x + width,
                label_y,
                item.printed,
                size=lay.label,
                font_weight="650",
                text_anchor="end",
            )
        )
        left = width * item.start / tile.scale if tile.scale else 0.0
        right = width * item.value / tile.scale if tile.scale else 0.0
        items.append(bar(x, label_y + 6, width, 8, TRACK))  # the scale, so a range reads as one
        items.append(bar(x + left, label_y + 6, right - left, 8, item.colour))
        label_y += 32
    items.append(text(x, label_y + 4, tile.caption, size=lay.small, fill=DARK.muted))
    return items


def tiles(summary: dict[str, Any]) -> list[Tile]:
    return [t for t in (accuracy_tile(summary), cost_tile(summary), reader_tile(summary)) if t]


def readme_block(summary: dict[str, Any]) -> str:
    """The card in the README: phones get the narrow layout; the card links to the benchmark."""
    said = [
        f"{t.title}: " + ", ".join(f"{b.label} {b.printed}" for b in t.bars) + f" ({t.caption})"
        for t in tiles(summary)
    ]
    alt = f"Benchmark of {summary['tasks']} hard web questions. " + ". ".join(said) + "."
    if words := footer(summary):
        alt += f" {words}"
    return "\n".join(
        [
            '<p align="center"><a href="#benchmark"><picture>',
            '  <source media="(max-width: 600px)" srcset="assets/benchmark3-card-narrow.svg">',
            f'  <img src="assets/benchmark3-card.svg" alt="{escape(alt, quote=True)}">',
            "</picture></a></p>",
        ]
    )


def card(summary: dict[str, Any], lay: Layout) -> str:
    tiles_ = tiles(summary)
    pad, gap = (28, 40) if lay.columns > 1 else (20, 30)
    head = f"{summary['tasks']} hard web questions"
    sub = "the same Claude Code in every setup"
    wide = lay.columns > 1
    items = [text(lay.width - pad, 42, "Benchmark ↓", size=15, fill=LINK, text_anchor="end")]
    items.append(text(pad, 44, head, size=26 if wide else 23, font_weight="700"))
    items.append(text(pad, 70, sub, size=16 if wide else 15, fill=DARK.muted))
    top, step, tile_h = (104, 0.0, 166.0) if wide else (110, 160.0, 128.0)
    width = (lay.width - 2 * pad - (lay.columns - 1) * gap) / lay.columns
    for index, tile in enumerate(tiles_):
        column, row = index % lay.columns, index // lay.columns
        x, y = pad + column * (width + gap), top + row * step
        items.extend(draw_tile(tile, x, y, width, lay))
        if lay.columns > 1 and column:
            items.append(_rule(x - gap / 2, y - 4, x - gap / 2, y + tile_h - 4))
        if lay.columns == 1 and index:
            items.append(_rule(pad, y - 18, lay.width - pad, y - 18))
    rows = -(-len(tiles_) // lay.columns)
    y = top + (rows - 1) * step + tile_h + (6 if lay.columns > 1 else 14)
    for line in _lines(footer(summary), lay.wrap):
        y += 20
        items.append(text(pad, y, line, size=lay.small, fill=DARK.muted))
    return _document(summary, tiles_, lay.width, int(y + 26), items)


def _rule(x1: float, y1: float, x2: float, y2: float) -> str:
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{EDGE}"/>'


def _document(
    summary: dict[str, Any], tiles: list[Tile], width: int, height: int, items: list[str]
) -> str:
    said = [
        f"{t.title}: " + ", ".join(f"{b.label} {b.printed}" for b in t.bars) + f" ({t.caption})"
        for t in tiles
    ]
    desc = ". ".join([*said, footer(summary)]).strip(". ") + "."
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"',
            f'     viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
            f'  <title id="title">Benchmark: {summary["tasks"]} hard web questions</title>',
            f'  <desc id="desc">{escape(desc)}</desc>',
            f'  <rect x=".5" y=".5" width="{width - 1}" height="{height - 1}" rx="16" '
            f'fill="{PANEL}" stroke="{EDGE}"/>',
            f'  <g font-family="{FONT}" fill="{DARK.ink}">',
            *(f"    {item}" for item in items),
            "  </g>",
            "</svg>",
            "",
        ]
    )
