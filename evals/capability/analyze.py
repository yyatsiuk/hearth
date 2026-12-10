"""Recount a frozen task file, valid runs and adjudicated grades without web or model calls."""

import argparse
import json
from collections import Counter
from html import escape
from pathlib import Path

from evals.capability.analyze_audit import accounting, adjudication_sensitivity, failure_accounting
from evals.capability.analyze_data import ARMS, ROWS, Cut, Freeze, InvalidAttempt, Trial, load
from evals.capability.analyze_stats import (
    Pair,
    codex_words,
    compare,
    costs,
    page_type_counts,
    primary_words,
    row_words,
    shell_words,
    wilson,
    wrong_words,
)
from evals.capability.chart import ChartRow, Count, Rows, description, write_charts
from evals.capability.tasks import read_jsonl

type Table = list[dict[str, object]]
CLAUDE = ("cc_hearth", "cc_builtin")
CODEX = ("cx_hearth", "cx_builtin")
SHELL = ("cc_hearth", "cc_shell")


def group(trials: list[Trial], prefix: str) -> list[Trial]:
    return [t for t in trials if t.task.row.startswith(prefix)]


def by_arm(trials: list[Trial]) -> dict[str, list[Trial]]:
    return {arm: [t for t in trials if t.run.arm == arm] for arm in ARMS}


def counts(trials: list[Trial], outcome: str = "CORRECT") -> dict[str, Count]:
    return {
        arm: Count(count=sum(t.grade.outcome == outcome for t in mine), total=len(mine))
        for arm, mine in by_arm(trials).items()
    }


def tally(label: str, trials: list[Trial]) -> Table:
    result: Table = []
    for arm, mine in by_arm(trials).items():
        n = len(mine)
        outcomes = Counter(t.grade.outcome for t in mine)
        interval = wilson(outcomes["CORRECT"], n)
        result.append(
            {
                "row": label,
                "arm": arm,
                "tasks": n,
                "correct": outcomes["CORRECT"],
                "wrong": outcomes["WRONG"],
                "no_answer": outcomes["NO ANSWER"],
                "low_95": interval[0] if interval else None,
                "high_95": interval[1] if interval else None,
            }
        )
    return result


def split(label: str, pair: Pair, *, p: bool = True) -> dict[str, object]:
    row: dict[str, object] = {
        "comparison": label,
        "tasks": pair.n,
        "both": pair.both,
        "left_only": pair.left,
        "right_only": pair.right,
        "neither": pair.neither,
    }
    if p:
        row["two_sided_p"] = pair.p
    return row


def repeat_results(trials: list[Trial]) -> tuple[Table, tuple[int, int]]:
    core = {t.task.id for t in trials if t.run.pass_number == 2}
    passes = [
        [t for t in trials if t.task.id in core and t.run.pass_number == p] for p in (1, 2, 3)
    ]
    deltas = [compare(data, *CLAUDE).difference for data in passes]
    result: Table = []
    for arm in CLAUDE:
        outcomes = [
            {t.task.id: t.grade.outcome for t in data if t.run.arm == arm} for data in passes
        ]
        unchanged = sum(len({o[task_id] for o in outcomes}) == 1 for task_id in core)
        result.append(
            {
                "arm": arm,
                "tasks": len(core),
                "pass_1": sum(v == "CORRECT" for v in outcomes[0].values()),
                "pass_2": sum(v == "CORRECT" for v in outcomes[1].values()),
                "pass_3": sum(v == "CORRECT" for v in outcomes[2].values()),
                "same_outcome": unchanged,
                "same_share": unchanged / len(core),
            }
        )
    return result, (deltas[1], deltas[2])


def unconfirmed_gold(changes: Path) -> set[str]:
    """Tasks whose before or after gold check stayed unverified, from reconcile's changes file."""
    return {
        row["id"]
        for row in read_jsonl(changes)
        if "unverified" in {row["before"]["status"], row["after"]["status"]}
    }


def sensitivities(first: list[Trial], unconfirmed: set[str] | None = None) -> Table:
    # Exclude each affected task from all arms, preserving the paired comparison.
    groups: list[tuple[str, set[str], set[str]]] = []
    for field in ("retry_browser", "archived_copy"):
        flagged = {t.task.id for t in first if getattr(t.run, field) is True}
        unknown = {
            t.task.id
            for t in first
            if t.run.arm.endswith("_hearth") and getattr(t.run, field) is None
        }
        groups.append((field, flagged, unknown))
    groups.append(
        ("either recovery route", groups[0][1] | groups[1][1], groups[0][2] | groups[1][2])
    )
    groups.append(("adapter host", {t.task.id for t in first if t.task.adapter}, set()))
    if unconfirmed is not None:
        groups.append(("unconfirmed gold", {t.task.id for t in first} & unconfirmed, set()))
    result = []
    for name, excluded, unknown in groups:
        for arm, count in counts([t for t in first if t.task.id not in excluded | unknown]).items():
            result.append(
                {
                    "excluding": name,
                    "flagged_tasks": len(excluded),
                    "unknown_tasks": len(unknown - excluded),
                    "arm": arm,
                    "correct": count.count,
                    "remaining_tasks": count.total,
                }
            )
    return result


def diagnostics(first: list[Trial]) -> dict[str, Table]:
    failures = Counter(
        (t.run.arm, t.grade.failure_tag or "unclassified") for t in first if not t.correct
    )
    tags = page_type_counts(first)
    data = {
        "Failure tags": [
            {"arm": arm, "failure": tag, "tasks": n} for (arm, tag), n in sorted(failures.items())
        ],
        "Random page types (tags may overlap)": [
            {"tag": tag, "tasks": n} for tag, n in sorted(tags.items())
        ],
        "Budgets and recovery (first pass)": [
            {
                "arm": arm,
                "budget_hits": sum(t.run.budget_hit for t in mine),
                "retry_correct": sum(t.correct and t.run.retry_browser is True for t in mine),
                "archive_correct": sum(t.correct and t.run.archived_copy is True for t in mine),
                "retry_unknown": sum(t.run.retry_browser is None for t in mine),
                "archive_unknown": sum(t.run.archived_copy is None for t in mine),
            }
            for arm, mine in by_arm(first).items()
        ],
        "Random sample hosts refused (failed tasks only)": [
            {
                "arm": arm,
                "refused_tasks": sum(
                    t.grade.failure_tag == "host refused by the tool"
                    for t in group(first, "A")
                    if t.run.arm == arm
                ),
            }
            for arm in ARMS
        ],
        "Exact code and missing-page cause": [
            {
                "arm": arm,
                "lenient_code": sum(t.grade.lenient_correct is True for t in mine),
                "code_measured": sum(t.grade.lenient_correct is not None for t in mine),
                "cause_correct": sum(t.grade.cause_correct is True for t in mine),
                "cause_measured": sum(t.grade.cause_correct is not None for t in mine),
            }
            for arm, mine in by_arm(first).items()
        ],
    }
    return data


def make_report(
    trials: list[Trial],
    fixture: bool,
    pin: Freeze,
    invalid: list[InvalidAttempt],
    unconfirmed: set[str] | None = None,
) -> tuple[Rows, dict[str, Table], list[str]]:
    first = [t for t in trials if t.run.pass_number == 1]
    a, b = group(first, "A"), group(first, "B")
    primary = compare(a, *CLAUDE)
    repeats, repeat_diffs = repeat_results(trials)
    shell, wrong, cx_a = (
        compare(first, *SHELL),
        compare(first, *CLAUDE, wrong=True),
        compare(a, *CODEX),
    )
    words = [
        primary_words(primary, repeat_diffs, page_types=page_type_counts(first)),
        codex_words(cx_a),
        shell_words(shell),
        wrong_words(wrong),
    ]
    plots = [ChartRow(name="Random pages", counts=counts(a))]
    row_counts = tally("A", a)
    row_pairs: Table = []
    for row, name in ROWS.items():
        subset = group(first, row)
        row_counts.extend(tally(row, subset))
        for pair in (CLAUDE, CODEX):
            comparison = compare(subset, *pair)
            row_pairs.append(split(f"{row} {pair[0]} / {pair[1]}", comparison, p=False))
            if row[0] != "A":
                agent = "Claude Code" if pair == CLAUDE else "Codex"
                words.append(f"{row} {name} ({agent}). {row_words(comparison)}")
        if row[0] != "A":
            plots.append(ChartRow(name=name, counts=counts(subset)))
    for section, before in (("before 100,000", True), ("from 100,000", False)):
        subset = [
            t
            for t in group(first, "B4")
            if t.task.position is not None and (t.task.position < 100_000) == before
        ]
        row_counts.extend(tally(f"B4 {section}", subset))
    tables = {
        "Primary (left is hearth)": [split("Claude Code, Block A", primary)],
        **failure_accounting(trials, invalid),
        "Secondary (descriptive, left is hearth)": [
            split("Claude Code, Block B", compare(b, *CLAUDE)),
            split("Claude Code, wrong answers", wrong),
            split("Claude Code, against shell", shell),
            split("Codex, Block A", cx_a),
            split("Codex, Block B", compare(b, *CODEX)),
        ],
        "Block A core across three passes": repeats,
        "Outcomes and 95% Wilson ranges": row_counts,
        "Discordant and concordant tasks": row_pairs,
        "Cost on tasks both arms answered correctly": [
            item for left, right in (CLAUDE, CODEX, SHELL) for item in costs(first, left, right)
        ],
        "Totals after excluding flagged tasks": sensitivities(first, unconfirmed),
        **diagnostics(first),
        "Primary sensitivity to adjudication (first pass, Block A)": adjudication_sensitivity(
            a, CLAUDE
        ),
        **accounting(trials, invalid),
    }
    return (
        Rows(
            fixture=fixture,
            codex_model=pin.codex_model,
            codex_effort=pin.codex_effort,
            rows=plots,
            repeat_reversal=any(d * primary.difference < 0 for d in repeat_diffs),
            wrong=counts(first, "WRONG"),
        ),
        tables,
        words,
    )


def table(rows: Table) -> list[str]:
    def cell(value: object) -> str:
        if value is None:
            return "—"
        return (
            (f"{value:.5g}" if isinstance(value, float) else str(value))
            .replace("|", "\\|")
            .replace("\n", " ")
        )

    if not rows:
        return ["No observations."]
    header = list(rows[0])
    return [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
        *["| " + " | ".join(cell(row[k]) for k in header) + " |" for row in rows],
    ]


def readme_section(rows: Rows) -> tuple[str, str]:
    """The README shows every row and one method line, for any measured outcome."""
    random_pages = rows.rows[0].counts["cc_hearth"].total
    n = rows.wrong["cc_hearth"].total
    method = (
        "We compared hearth and built-in web tools on "
        f"{random_pages} randomly drawn pages and {n - random_pages} capability and control tasks. "
        "Claude Code also ran with a network shell."
    )
    if rows.wrong["cx_hearth"].total != n:
        method += f" Codex ran on {rows.wrong['cx_hearth'].total} of the {n} tasks."
    alt = escape(description(rows), quote=True)
    asset = "." if rows.fixture else "assets"
    title = "## Invented fixture · Benchmarks" if rows.fixture else "## Benchmarks"
    counts = rows.rows[0].counts
    facts = []
    for client, label in (("cc", "Claude Code"), ("cx", "Codex")):
        h, b = counts[f"{client}_hearth"], counts[f"{client}_builtin"]
        facts.append(
            f"{label} answered {h.count}/{h.total} random-page questions correctly "
            f"with hearth and {b.count}/{b.total} with its built-in web tools."
        )
    if rows.repeat_reversal:
        facts.append("On random pages the two were level across passes.")
    snippet = [
        title,
        "",
        "<picture>",
        f'  <source media="(prefers-color-scheme: dark)" srcset="{asset}/capability-dark.svg">',
        f'  <img src="{asset}/capability-light.svg" alt="{alt}">',
        "</picture>",
        "",
        " ".join(facts),
        "",
        method + " [Method and results](docs/BENCHMARKS.md)",
        "",
    ]
    return method, "\n".join(snippet)


def analyze(  # noqa: PLR0913 -- frozen input paths and declared cut
    tasks: Path,
    runs: Path,
    grades: Path,
    out: Path,
    pin_path: Path,
    invalid_runs: list[Path],
    *,
    cut: Cut = "none",
    fixture: bool = False,
    gold_changes: Path | None = None,
) -> None:
    trials = load(tasks, runs, grades, cut, fixture)
    if not invalid_runs or len({path.resolve() for path in invalid_runs}) != len(invalid_runs):
        raise ValueError("supply each invalid-attempt journal exactly once")
    invalid = [row for path in invalid_runs for row in InvalidAttempt.read(path)]
    pin = Freeze.model_validate_json(pin_path.read_bytes())
    unconfirmed = unconfirmed_gold(gold_changes) if gold_changes else None
    rows, tables, words = make_report(trials, fixture, pin, invalid, unconfirmed)
    out.mkdir(parents=True, exist_ok=True)
    title = "Invented fixture — no benchmark results" if fixture else "Capability benchmark"
    report = [
        f"# {title}",
        "",
        *[s + "\n" for s in words],
        f"Hearth commit `{pin.commit}`. Both Codex arms used `{pin.codex_model}` "
        f"with `{pin.codex_effort}` reasoning effort.",
        "",
    ]
    for name, records in tables.items():
        report.extend([f"## {name}", "", *table(records), ""])
    (out / "report.md").write_text("\n".join(report), encoding="utf-8")
    method, section = readme_section(rows)
    (out / "readme-section.md").write_text(section, encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps(
            {
                "fixture": fixture,
                "pin": pin.model_dump(),
                "cut": cut,
                "report_wording": words,
                "readme_method": method,
                "tables": tables,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (out / "rows.json").write_text(rows.model_dump_json(indent=2) + "\n", encoding="utf-8")
    write_charts(rows, out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tasks", "runs", "grades", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pin", type=Path, required=True, help="pin.json from the frozen runtime")
    parser.add_argument(
        "--invalid-runs",
        type=Path,
        action="append",
        required=True,
        help="one invalid-attempt journal; repeat for every pass and no-tool job",
    )
    parser.add_argument(
        "--fixture", action="store_true", help="invented data only, watermark outputs"
    )
    parser.add_argument("--cut", choices=["none", "codex-50", "a-80"], default="none")
    parser.add_argument(
        "--gold-changes",
        type=Path,
        help="reconcile's changes file; also total without tasks a gold check left unverified",
    )
    args = parser.parse_args()
    try:
        analyze(
            args.tasks,
            args.runs,
            args.grades,
            args.out,
            args.pin,
            args.invalid_runs,
            cut=args.cut,
            fixture=args.fixture,
            gold_changes=args.gold_changes,
        )
    except (OSError, ValueError) as error:
        parser.exit(2, f"Analysis stopped: {error}\n")


if __name__ == "__main__":
    main()
