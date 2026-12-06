"""Regenerate both README chart pairs with python evals/neutral/readme_chart.py."""

import tomllib
from html import escape
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[1] / "assets"
WIDTH = 460
INSET = 4
BAR = WIDTH - 2 * INSET
ORANGE = "#EA580C"


class Palette(NamedTuple):
    ink: str
    blue: str
    grey: str


THEMES = {
    "light": Palette("#24292f", "#40698b", "#b9c2ca"),
    "dark": Palette("#f0f6fc", "#80aacb", "#545f6b"),
}


def label(x: int, y: int, value: str, *, end: bool = False, bold: bool = False) -> str:
    anchor = "end" if end else "start"
    weight = "650" if bold else "400"
    return (
        f'<text x="{x}" y="{y}" text-anchor="{anchor}" '
        f'font-weight="{weight}">{escape(value)}</text>'
    )


def rect(x: float, y: int, width: float, height: int, colour: str) -> str:
    return f'<rect x="{x:.2f}" y="{y}" width="{width:.2f}" height="{height}" fill="{colour}"/>'


def svg(title: str, desc: str, height: int, ink: str, items: list[str]) -> str:
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}"',
            f'     viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title desc">',
            f'  <title id="title">{escape(title)}</title>',
            f'  <desc id="desc">{escape(desc)}</desc>',
            f'  <g font-family="system-ui, sans-serif" font-size="17" fill="{ink}">',
            *(f"    {item}" for item in items),
            "  </g>",
            "</svg>",
            "",
        ]
    )


def public_questions(theme: Palette, total: int, outcomes: dict[str, list[int]]) -> str:
    colours = (ORANGE, theme.blue, theme.grey)
    items = [label(INSET, 20, f"Out of {total}", bold=True)]
    for key_x, name, colour in zip(
        (159, 257, 348), ("Correct", "Wrong", "No answer"), colours, strict=True
    ):
        items.extend([rect(key_x, 8, 10, 12, colour), label(key_x + 15, 20, name)])
    descriptions = []
    for row, (name, counts) in enumerate(outcomes.items()):
        if len(counts) != len(colours) or sum(counts) != total:
            raise ValueError(f"Expected correct, wrong and no-answer counts totalling {total}")
        y = 54 + 48 * row
        items.append(label(INSET, y, name))
        x = float(INSET)
        for count, colour, column in zip(counts, colours, (231, 320, 446), strict=True):
            width = BAR * count / total
            items.extend(
                [label(column, y, str(count), end=True), rect(x, y + 8, width, 11, colour)]
            )
            x += width
        descriptions.append(
            f"{name}: {counts[0]} correct, {counts[1]} wrong, {counts[2]} no answer"
        )
    return svg(
        f"Answers out of {total}",
        ". ".join(descriptions),
        33 + 48 * len(outcomes),
        theme.ink,
        items,
    )


def tool_cost(theme: Palette, baseline: int, tokens: dict[str, int]) -> str:
    items = []
    maximum = max(tokens.values())
    for row, (name, count) in enumerate(tokens.items()):
        y = 22 + 47 * row
        colour = ORANGE if name.startswith("hearth ") else theme.blue
        items.extend(
            [
                label(INSET, y, name),
                label(WIDTH - INSET, y, f"{count:,}", end=True, bold=True),
                rect(INSET, y + 8, BAR * count / maximum, 11, colour),
            ]
        )
    desc = ", ".join(f"{name} {count:,}" for name, count in tokens.items())
    return svg(
        "Input tokens added per idle turn",
        f"Above a {baseline}-token baseline: {desc}.",
        47 * len(tokens),
        theme.ink,
        items,
    )


def main() -> None:
    with (HERE / "readme-charts.toml").open("rb") as source:
        data = tomllib.load(source)
    for variant, theme in THEMES.items():
        public = public_questions(theme, data["public"]["questions"], data["public"]["outcomes"])
        cost = tool_cost(theme, data["cost"]["baseline"], data["cost"]["own_tokens"])
        (ASSETS / f"public-questions-{variant}.svg").write_text(public, encoding="utf-8")
        (ASSETS / f"tool-list-cost-{variant}.svg").write_text(cost, encoding="utf-8")


if __name__ == "__main__":
    main()
