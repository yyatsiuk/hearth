"""Write benchmark 3's charts and generated Markdown from evals/capability/b3-summary.json
and, for the later runs of the main comparison, b3-1226-summary.json and b3-1225-summary.json.

    uv run python -m evals.capability.b3_summary   # recount the private grades (counts only)
    uv run python -m evals.capability.b3_report    # charts, README block, BENCHMARKS tables
    uv run python -m evals.capability.b3_report --check   # exit 1 if any output is stale

Only the text between the `b3-...:start` and `b3-...:end` markers is generated.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.capability import b3_card, b3_chart, b3_latest
from evals.capability.b3_details import measured
from evals.capability.b3_readme import gains_bullet, own_tools_bullet, readme_block
from evals.capability.b3_tables import results_block
from evals.capability.b3_words import BASELINE, PRIMARY

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SUMMARY = HERE / "b3-summary.json"


def splice(document: str, name: str, body: str) -> str:
    start, end = f"<!-- b3-{name}:start -->", f"<!-- b3-{name}:end -->"
    head, found, rest = document.partition(start)
    _, closed, tail = rest.partition(end)
    if not found or not closed:
        raise ValueError(f"markers for b3-{name} are missing")
    return f"{head}{start}\n{body}\n{end}{tail}"


def outputs(
    summary: dict[str, Any], latest: dict[str, Any], earlier: dict[str, Any]
) -> dict[Path, str]:
    files: dict[Path, str] = {}
    for variant, theme in b3_chart.THEMES.items():
        files[REPO / "assets" / f"benchmark3-{variant}.svg"] = b3_chart.headline(summary, theme)
        if PRIMARY in measured(summary):
            files[REPO / "assets" / f"benchmark3-groups-{variant}.svg"] = b3_chart.by_row(
                summary, theme, BASELINE, PRIMARY
            )
    files[REPO / "assets" / "benchmark3-card.svg"] = b3_card.card(latest, b3_card.WIDE)
    files[REPO / "assets" / "benchmark3-card-narrow.svg"] = b3_card.card(latest, b3_card.NARROW)
    readme = REPO / "README.md"
    page = splice(readme.read_text(encoding="utf-8"), "card", b3_card.readme_block(latest))
    files[readme] = splice(page, "readme", readme_block(summary, latest))
    bench = REPO / "docs" / "BENCHMARKS.md"
    page = splice(bench.read_text(encoding="utf-8"), "results", results_block(summary))
    history = [own_tools_bullet(summary), gains_bullet(summary)]
    files[bench] = splice(page, "latest", b3_latest.benchmarks_block(latest, earlier, history))
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary", type=Path, default=SUMMARY)
    parser.add_argument("--latest", type=Path, default=b3_latest.LATEST)
    parser.add_argument("--earlier", type=Path, default=b3_latest.EARLIER)
    parser.add_argument("--check", action="store_true", help="exit 1 if any output is stale")
    args = parser.parse_args()
    summary = json.loads(args.summary.read_text(encoding="utf-8"))
    stale = []
    latest = json.loads(args.latest.read_text(encoding="utf-8"))
    earlier = json.loads(args.earlier.read_text(encoding="utf-8"))
    for path, content in outputs(summary, latest, earlier).items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == content:
            continue
        stale.append(path.relative_to(REPO))
        if not args.check:
            path.write_text(content, encoding="utf-8")
    if args.check and stale:
        sys.exit("stale: " + ", ".join(map(str, stale)))
    print(f"{'stale' if args.check else 'wrote'}: {', '.join(map(str, stale)) or 'nothing'}")


if __name__ == "__main__":
    main()
