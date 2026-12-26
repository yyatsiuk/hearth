"""The README's results card: three headline numbers from b3-1225-summary.json, on one dark panel.

A dark panel reads well on light and dark pages, so the card needs no theme pair. It has a wide
layout and a narrow one for phones; the README's <picture> picks one by screen width. Every
title is chosen from the paired verdict and the medians, so the card stays true if the data
change: "Right more often" only when the difference is significant, "Faster" and "Cheaper" only
when the median is lower. `lowest` serves the README's text, not the card.
"""

from html import escape
from typing import Any, NamedTuple

from evals.capability import b3_latest
from evals.capability.b3_chart import FONT, THEMES, bar, text
from evals.capability.b3_details import measured
from evals.capability.b3_names import SHOWN_READERS, setup_name
from evals.capability.b3_words import (
    BASELINE,
    HEARTH_PUBLIC,
    PLAYWRIGHT,
    money,
    shown,
    shown_playwright,
    tokens,
    verdict,
)

INSTALLED = "cc_hearth_installed"
DARK = THEMES["dark"]
PANEL, EDGE, LINK, TRACK = "#161b22", "#30363d", "#4493f8", "#272e38"


class Bar(NamedTuple):
    label: str
    value: float
    printed: str
    colour: str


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


def _bars(alone: float, added: float, printed: tuple[str, str]) -> tuple[Bar, Bar]:
    return (
        Bar(setup_name(BASELINE), alone, printed[0], DARK.alone),
        Bar(setup_name(INSTALLED), added, printed[1], DARK.hearth),
    )


def accuracy_tile(latest: dict[str, Any]) -> Tile:
    pair = b3_latest.pair(latest)
    alone, added, total = pair["right_correct"], pair["left_correct"], latest["tasks"]
    title = {"ahead": "Right more often", "none": "Right as often", "behind": "Right less often"}
    bars = _bars(alone, added, (str(alone), str(added)))
    return Tile(title[verdict(pair)], str(added), bars, total, f"correct answers out of {total}")


def _median_tile(
    latest: dict[str, Any], key: str, show: Any, titles: tuple[str, str, str], caption: str
) -> Tile:
    """`titles` are for a printed value that is equal, lower and higher with hearth."""
    alone, added = latest["alone"][key], latest["with"][key]
    same, lower, higher = titles
    title = same if show(alone) == show(added) else lower if added < alone else higher
    bars = _bars(alone, added, (show(alone), show(added)))
    return Tile(title, show(added), bars, max(alone, added), caption)


def _seconds(value: float) -> str:
    return f"{value:.1f} s"


def time_tile(latest: dict[str, Any]) -> Tile:
    titles = ("Same time", "Faster", "Slower")
    return _median_tile(latest, "median_seconds", _seconds, titles, "typical time per question")


def cost_tile(latest: dict[str, Any]) -> Tile:
    titles = ("Same cost to run", "Cheaper to run", "Dearer to run")
    return _median_tile(latest, "median_cost_usd", money, titles, "typical cost per question")


def rivals(summary: dict[str, Any]) -> list[str]:
    """The similar tools shown beside hearth, each Claude Code's only web tool."""
    done = measured(summary)
    playwright = shown_playwright(summary)
    return [
        playwright if arm == PLAYWRIGHT else arm
        for arm in SHOWN_READERS
        if arm != HEARTH_PUBLIC and arm in done
    ]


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
        filled = width * item.value / tile.scale if tile.scale else 0.0
        items.append(bar(x, label_y + 6, width, 8, TRACK))  # the scale
        items.append(bar(x, label_y + 6, filled, 8, item.colour))
        label_y += 32
    items.append(text(x, label_y + 4, tile.caption, size=lay.small, fill=DARK.muted))
    return items


def tiles(latest: dict[str, Any]) -> list[Tile]:
    return [accuracy_tile(latest), time_tile(latest), cost_tile(latest)]


def _head(latest: dict[str, Any]) -> tuple[str, str]:
    return (
        f"{latest['tasks']} hard web questions",
        f"{b3_latest.day(latest)} \u00b7 hearth {latest['hearth']}",
    )


def _said(latest: dict[str, Any]) -> str:
    return ". ".join(
        f"{t.title}: " + ", ".join(f"{b.label} {b.printed}" for b in t.bars) + f" ({t.caption})"
        for t in tiles(latest)
    )


FOOTER = "The same Claude Code in both setups, on the same questions, the same day."


def readme_block(latest: dict[str, Any]) -> str:
    """The card in the README: phones get the narrow layout; the card links to the benchmark."""
    head, sub = _head(latest)
    alt = f"Benchmark of {head}, {sub}. {_said(latest)}."
    return "\n".join(
        [
            '<p align="center"><a href="#benchmark"><picture>',
            '  <source media="(max-width: 600px)" srcset="assets/benchmark3-card-narrow.svg">',
            f'  <img src="assets/benchmark3-card.svg" alt="{escape(alt, quote=True)}">',
            "</picture></a></p>",
        ]
    )


def card(latest: dict[str, Any], lay: Layout) -> str:
    tiles_ = tiles(latest)
    pad, gap = (28, 40) if lay.columns > 1 else (20, 30)
    head, sub = _head(latest)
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
    for line in _lines(FOOTER, lay.wrap):
        y += 20
        items.append(text(pad, y, line, size=lay.small, fill=DARK.muted))
    return _document(latest, lay.width, int(y + 26), items)


def _rule(x1: float, y1: float, x2: float, y2: float) -> str:
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{EDGE}"/>'


def _document(latest: dict[str, Any], width: int, height: int, items: list[str]) -> str:
    head, sub = _head(latest)
    desc = f"{_said(latest)}. {FOOTER}"
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"',
            f'     viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
            f'  <title id="title">{escape(f"Benchmark: {head}, {sub}")}</title>',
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
