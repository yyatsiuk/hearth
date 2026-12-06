"""Regenerate the README's public-question chart with python evals/neutral/readme_chart.py."""

import csv
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTPUT = HERE.parents[1] / "assets/public-questions.svg"


def render() -> str:
    with (HERE / "readme-scores.csv").open(encoding="utf-8", newline="") as data:
        rows = list(csv.DictReader(data))
    # Only arms that answered the same full sample can share this scale.
    (denominator,) = {int(row["questions"]) for row in rows}
    title = f"Correct answers out of {denominator}"
    description = ", ".join(f"{escape(row['label'])} {int(row['correct'])}" for row in rows)
    height = 52 + 46 * len(rows)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="448" height="{height}"',
        f'     viewBox="0 0 448 {height}" role="img" aria-labelledby="title desc">',
        f'  <title id="title">{title}</title>',
        f'  <desc id="desc">{description}.</desc>',
        """  <style>
    text { font-family: system-ui, sans-serif; fill: #24292f; }
    .panel { fill: #f6f8fa; } .track { fill: #d5dce2; }
    .bar { fill: #586c7d; } .hearth { fill: #bc4c00; }
    @media (prefers-color-scheme: dark) {
      text { fill: #f0f6fc; } .panel { fill: #161b22; } .track { fill: #303943; }
      .bar { fill: #92a7b8; } .hearth { fill: #ff995b; }
    }
  </style>""",
        '  <rect class="panel" width="100%" height="100%" rx="10"/>',
        f'  <text x="16" y="29" font-size="20" font-weight="650">{title}</text>',
    ]
    for index, row in enumerate(rows):
        score = int(row["correct"])
        label = escape(row["label"])
        y = 58 + 46 * index
        width = 416 * score / denominator
        color = "hearth" if label == "hearth" else "bar"
        lines.extend(
            [
                f'  <text x="16" y="{y}" font-size="17">{label}</text>',
                f'  <text x="432" y="{y}" text-anchor="end" font-size="17"'
                f' font-weight="650">{score}</text>',
                f'  <rect class="track" x="16" y="{y + 7}" width="416" height="8"/>',
                f'  <rect class="{color}" x="16" y="{y + 7}" width="{width:.2f}" height="8"/>',
            ]
        )
    return "\n".join([*lines, "</svg>", ""])


if __name__ == "__main__":
    OUTPUT.write_text(render(), encoding="utf-8")
