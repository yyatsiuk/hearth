"""Redraw the two README panels from an analysis rows.json file."""

import argparse
from html import escape
from pathlib import Path

from evals.capability.analyze_data import ARMS, ROWS, Record
from evals.neutral.readme_chart import ORANGE, THEMES, Palette, label
from pydantic import Field

TITLE = "Tasks answered correctly, with hearth and with the agent's built-in web tools"


class Count(Record):
    count: int = Field(ge=0)
    total: int = Field(ge=0)

    @property
    def text(self) -> str:
        return f"{self.count}/{self.total}" if self.total else "no tasks"


class ChartRow(Record):
    name: str
    counts: dict[str, Count]


class Rows(Record):
    fixture: bool
    codex_model: str
    codex_effort: str
    repeat_reversal: bool
    rows: list[ChartRow]
    wrong: dict[str, Count]


def description(data: Rows) -> str:
    legend = (
        "Claude Code with hearth, built-in tools and a shell, "
        "then Codex with hearth and built-in tools"
    )
    counts = [f"{r.name}: {', '.join(r.counts[arm].text for arm in ARMS)}." for r in data.rows]
    wrong = ", ".join(data.wrong[arm].text for arm in ARMS)
    return " ".join([legend + ".", *counts, f"Wrong answers in the same order: {wrong}."])


def glyph(x: float, y: int, colour: str, *, shell: bool = False) -> str:
    if shell:
        return (
            f'<path d="M{x:.1f} {y - 4} l4 4 -4 4 -4 -4 z" fill="none" '
            f'stroke="{colour}" stroke-width="1.8"/>'
        )
    return f'<circle cx="{x:.1f}" cy="{y}" r="4.6" fill="{colour}"/>'


def plot_row(row: ChartRow, start: int, y: int, prefix: str, theme: Palette) -> list[str]:
    names = ("builtin", "hearth", "shell") if prefix == "cc" else ("builtin", "hearth")
    items = []
    positions = []
    for name, colour, shift in zip(
        names, (theme.grey, ORANGE, theme.ink), (-4, 4, 0), strict=False
    ):
        count = row.counts[f"{prefix}_{name}"]
        if not count.total:
            continue
        x = start + 220 * count.count / count.total
        positions.append(x)
        items.append(glyph(x, y + shift, colour, shell=name == "shell"))
        if name == "shell":
            items.append(label(start + 292, y + 4, count.text, end=True))
        else:
            items.append(
                f'<text x="{x:.1f}" y="{y + (-13 if name == "builtin" else 21)}" '
                f'text-anchor="middle">{count.text}</text>'
            )
    if len(positions) >= 2:
        items.insert(
            0,
            f'<line x1="{positions[0]:.1f}" y1="{y - 4}" '
            f'x2="{positions[1]:.1f}" y2="{y + 4}" stroke="{theme.grey}" stroke-width="2"/>',
        )
    else:
        items.append(label(start + 60, y + 4, "No tasks in this draw"))
    return items


def draw(data: Rows, theme: Palette) -> str:
    title = ("Invented fixture · " if data.fixture else "") + TITLE
    items = [label(14, 27, title, bold=True)]
    for start, name in [
        (216, "Claude Code (Sonnet 5.5)"),
        (540, f"Codex ({data.codex_model}, {data.codex_effort})"),
    ]:
        items.append(label(start, 60, name, bold=True))
        for percent in (0, 50, 100):
            x = start + 220 * percent // 100
            items.append(f'<text x="{x}" y="92" text-anchor="middle">{percent}%</text>')
            items.append(
                f'<path d="M{x} 99 V{106 + 56 * len(data.rows)}" '
                f'stroke="{theme.grey}" opacity=".35"/>'
            )
    items.append(label(508, 92, "Shell", end=True))
    for i, row in enumerate(data.rows):
        y = 128 + i * 56
        if i in (1, 8):
            items.append(f'<path d="M14 {y - 26} H793" stroke="{theme.grey}"/>')
        items.append(label(14, y + 4, row.name))
        items.extend(plot_row(row, 216, y, "cc", theme))
        items.extend(plot_row(row, 540, y, "cx", theme))
    y = 143 + len(data.rows) * 56
    for x, name, colour, is_shell in [
        (20, "Built-in web tools", theme.grey, False),
        (197, "hearth", ORANGE, False),
        (289, "Full Claude Code with a shell, no hearth", theme.ink, True),
    ]:
        items.extend([glyph(x, y - 4, colour, shell=is_shell), label(x + 12, y, name)])
    items.append(
        label(
            14,
            y + 31,
            "Wrong answers · Claude Code: "
            + ", ".join(
                f"{name} {data.wrong[arm].text}"
                for name, arm in zip(("hearth", "built-in", "shell"), ARMS[:3], strict=True)
            ),
        )
    )
    items.append(
        label(
            14,
            y + 52,
            "Wrong answers · Codex: "
            + ", ".join(
                f"{name} {data.wrong[arm].text}"
                for name, arm in zip(("hearth", "built-in"), ARMS[3:], strict=True)
            ),
        )
    )
    height = y + 65
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="810" height="{height}" '
            f'viewBox="0 0 810 {height}" role="img" aria-labelledby="cap-title cap-desc">',
            f'<title id="cap-title">{escape(title)}</title>',
            f'<desc id="cap-desc">{escape(description(data))}</desc>',
            f'<g font-family="system-ui, sans-serif" font-size="13" fill="{theme.ink}">',
            *items,
            "</g></svg>",
            "",
        ]
    )


def write_charts(data: Rows, out: Path) -> None:
    if [r.name for r in data.rows] != [
        "Random pages",
        *(name for k, name in ROWS.items() if k[0] != "A"),
    ]:
        raise ValueError("rows file must follow the protocol order")
    for counts in [data.wrong, *(r.counts for r in data.rows)]:
        if set(counts) != set(ARMS) or any(c.count > c.total for c in counts.values()):
            raise ValueError("invalid arm counts")
    for name, theme in THEMES.items():
        (out / f"capability-{name}.svg").write_text(draw(data, theme), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    args = parser.parse_args()
    write_charts(Rows.model_validate_json(args.rows.read_bytes()), args.rows.parent)
