"""Comparable run records, reports and a ratchet that rejects missing evidence."""

from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median

from pydantic import Field

from hearth.evalkit.cases import Case
from hearth.evalkit.score import CaseScore
from hearth.models import BrowserTimings, Frozen


class Run(Frozen):
    label: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    results: tuple[CaseScore, ...]

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "results.json").write_text(
            self.model_dump_json(indent=2), encoding="utf-8", newline="\n"
        )
        (directory / "report.md").write_text(report(self), encoding="utf-8", newline="\n")


def categories(run: Run) -> dict[str, tuple[CaseScore, ...]]:
    return {
        name: tuple(r for r in run.results if r.category == name)
        for name in sorted({r.category for r in run.results})
    }


def metric_mean(rows: tuple[CaseScore, ...], metric: str) -> float | None:
    values = [float(getattr(row, metric)) for row in rows if getattr(row, metric + "_defined")]
    return mean(values) if values else None


def _percentage(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def report(run: Run) -> str:
    lines = [
        f"# Eval: {run.label}",
        "",
        "| Category | Cases | Status | Returned | Recall | Spacing | Noise | Structure | "
        "Mean ms | Median ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    groups = categories(run) | {
        "ALL": tuple(row for row in run.results if row.expect == "ok"),
        "OTHER STATUS": tuple(row for row in run.results if row.expect != "ok"),
    }
    for name, rows in groups.items():
        if rows:
            timings = [row.ms for row in rows if row.ms_defined]
            mean_ms = f"{mean(timings):.0f}" if timings else "—"
            median_ms = f"{median(timings):.0f}" if timings else "—"
            metrics = [
                metric_mean(rows, field) for field in ("recall", "spacing", "noise", "structure")
            ]
            lines.append(
                f"| {name} | {len(rows)} | {mean(r.status_ok for r in rows):.1%} | "
                f"{sum(r.returned for r in rows)}/{len(rows)} | "
                + " | ".join(_percentage(value) for value in metrics)
                + f" | {mean_ms} | {median_ms} |"
            )
    lines += _timings(groups)
    lines += ["", "## Cases needing attention", ""]
    for row in sorted(run.results, key=lambda r: (r.passed, r.recall - r.noise + r.structure)):
        if not row.passed:
            lines.append(
                f"- {row.id}: status={row.status}, kind={row.block_kind}, "
                f"recall={row.recall:.1%}, noise={row.noise:.1%}, structure={row.structure:.1%}"
            )
            lines.extend(f"  - Missing: {needle}" for needle in row.missing_needles)
            if row.error:
                lines.append(f"  - Error: {row.error}")
    return "\n".join(lines) + "\n"


def _timings(groups: dict[str, tuple[CaseScore, ...]]) -> list[str]:
    if not any(
        getattr(row.timings, field) is not None
        for rows in groups.values()
        for row in rows
        for field in BrowserTimings.model_fields
    ):
        return ["", "Browser phase timings were not recorded for this run."]
    lines = [
        "",
        "## Browser phase medians (ms)",
        "",
        "Scroll includes reveal tracking and the final settle; unmeasured phases are —.",
        "",
        "| Category | Navigation | Settle | Scroll | Snapshot | Extraction |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, rows in groups.items():
        if not rows:
            continue
        values = []
        for field in BrowserTimings.model_fields:
            samples = [value for row in rows if (value := getattr(row.timings, field)) is not None]
            values.append(f"{median(samples):.0f}" if samples else "—")
        lines.append("| " + name + " | " + " | ".join(values) + " |")
    return lines


def ratchet_errors(previous: Run, current: Run) -> tuple[str, ...]:
    errors: list[str] = []
    new = {r.id: r for r in current.results}
    for old in previous.results:
        item = new.get(old.id)
        if item is None:
            errors.append(f"Missing case: {old.id}")
        elif old.fingerprint != item.fingerprint:
            errors.append(f"Case definition changed: {old.id}; establish an explicit new baseline")
        elif old.passed and not item.passed:
            errors.append(f"Previously passing case failed: {old.id}")
    new_groups = categories(current)
    for name, old_rows in categories(previous).items():
        rows = new_groups.get(name, ())
        before, after = metric_mean(old_rows, "recall"), metric_mean(rows, "recall")
        if not rows or (before is not None and (after is None or after < before - 0.02000001)):
            errors.append(f"Category recall regressed by more than two points: {name}")
    return tuple(errors)


# A site that refuses the capture says nothing about the code under test.
_REFUSED = frozenset({"blocked", "login_wall", "consent_wall"})


def _percent(value: float) -> str:
    return f"{value:.1%}"


def _worse(old: CaseScore, new: CaseScore) -> list[str]:
    """The scores of a case that fell, in words."""
    worse = [
        f"{name} {_percent(before)} → {_percent(after)}"
        for name, before, after, drop in (
            ("recall", old.recall, new.recall, True),
            ("structure", old.structure, new.structure, True),
            ("noise", old.noise, new.noise, False),
        )
        if (after < before - 1e-9 if drop else after > before + 1e-9)
    ]
    if new.error and not old.error:
        worse.append(f"error: {new.error}")
    return worse


def verdict(previous: Run, current: Run) -> tuple[str, bool]:
    """What changed against the accepted run, in a few lines, and whether anything regressed.

    Only the cases the run contains are checked, so it also serves `--only` and `--category`.
    """
    accepted = {r.id: r for r in previous.results}
    regressed: list[str] = []
    refused: list[str] = []
    opened: list[str] = []
    improved: list[str] = []
    changed: list[str] = []
    checked = 0
    for new in current.results:
        old = accepted.get(new.id)
        if old is None:
            continue
        checked += 1
        if new.status != old.status:
            kind = f" ({new.block_kind})" if new.block_kind else ""
            if old.status == "ok" and new.status in _REFUSED:
                refused.append(f"{new.id}{kind}")
            elif old.status in _REFUSED and new.status == "ok":
                opened.append(new.id)
            elif old.expect != new.expect and new.passed:
                changed.append(new.id)
            else:
                regressed.append(f"{new.id}: status {old.status} → {new.status}{kind}")
            continue
        worse = _worse(old, new)
        if worse:
            lost = [n for n in new.missing_needles if n not in old.missing_needles][:2]
            detail = "; missing: " + " | ".join(f'"{n[:80]}"' for n in lost) if lost else ""
            regressed.append(f"{new.id}: " + ", ".join(worse) + detail)
        elif new.recall > old.recall or new.structure > old.structure or new.noise < old.noise:
            improved.append(new.id)
    lines = [
        f'Checked {checked} of {len(previous.results)} cases against accepted "{previous.label}".'
    ]
    if regressed:
        lines += [f"Regressed ({len(regressed)}):", *(f"- {item}" for item in regressed)]
    if refused:
        lines.append(
            f"Blocked at capture ({len(refused)}): " + ", ".join(refused) + ". The site refused "
            "this capture; it is not scored. Capture again later with `hearth eval capture --only`."
        )
    if opened:
        lines.append(
            f"Now readable ({len(opened)}): " + ", ".join(opened) + ". The site refused the "
            "accepted capture and served this one; the case still expects a refusal."
        )
    if changed:
        lines.append(
            f"Expectation changed ({len(changed)}): " + ", ".join(changed) + ". The case asks for "
            "another status than the accepted run did, and this run gives it."
        )
    if improved:
        lines.append(f"Improved ({len(improved)}): " + ", ".join(improved))
    lines.append("Verdict: " + ("REGRESSED" if regressed else "OK"))
    return "\n".join(lines), not regressed


def acceptance_errors(cases: tuple[Case, ...], current: Run) -> tuple[str, ...]:
    expected = {case.id: case.fingerprint for case in cases}
    actual = {row.id: row.fingerprint for row in current.results}
    errors = []
    if len(actual) != len(current.results):
        errors.append("Run contains duplicate result IDs")
    if actual.keys() != expected.keys():
        errors.append("Acceptance requires every current eval case")
    for identifier, fingerprint in expected.items():
        if identifier in actual and fingerprint != actual[identifier]:
            errors.append(f"Current case definition differs from run: {identifier}")
    if any(row.error for row in current.results):
        errors.append("Cannot accept a run with missing captures or execution errors")
    return tuple(errors)


def reconcile_cases(previous: Run, before: tuple[Case, ...], after: tuple[Case, ...]) -> Run:
    """Retain score floors and passing obligations when the maintainer changes cases."""
    if failures := acceptance_errors(before, previous):
        raise ValueError("Previous cases do not match the accepted ratchet: " + "; ".join(failures))
    old_cases = {case.id: case for case in before}
    current_ids = {case.id: case for case in after}
    rows: list[CaseScore] = []
    for old in previous.results:
        target = current_ids.get(old.id)
        if target is None:
            matches = [case for case in after if case.url == old_cases[old.id].url]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous renamed case for {old.id}")
            target = matches[0] if matches else None
        if target is not None:
            definition = old_cases[old.id]
            rows.append(
                old.model_copy(
                    update={
                        "id": target.id,
                        "category": target.category,
                        "fingerprint": target.fingerprint,
                        "recall_defined": bool(definition.needles),
                        "spacing_defined": bool(definition.needles) and old.recall > 0,
                        "noise_defined": bool(definition.anti_needles),
                        "structure_defined": any(definition.structure.model_dump().values()),
                    }
                )
            )
    return previous.model_copy(update={"results": tuple(rows)})


def compare(first: Run, second: Run) -> str:
    left = {r.id: r for r in first.results}
    rows: list[tuple[float, str]] = []
    for right in second.results:
        old = left.get(right.id)
        if old is None:
            rows.append((0, f"{right.id}: added"))
            continue
        delta = right.recall - old.recall
        rows.append(
            (
                delta,
                f"{right.id}: recall {delta:+.1%}, noise {right.noise - old.noise:+.1%}, "
                f"structure {right.structure - old.structure:+.1%}, "
                f"status {old.status} → {right.status}",
            )
        )
    rows.extend(
        (-1, f"{key}: MISSING") for key in left if key not in {r.id for r in second.results}
    )
    category_lines = [
        "## Category deltas (second minus first)",
        "",
        "| Category | Recall | Noise | Structure |",
        "| --- | ---: | ---: | ---: |",
    ]
    previous = categories(first)
    for name, values in categories(second).items():
        old_values = previous.get(name)
        if old_values:
            deltas = []
            for metric in ("recall", "noise", "structure"):
                before, after = metric_mean(old_values, metric), metric_mean(values, metric)
                deltas.append("—" if before is None or after is None else f"{after - before:+.1%}")
            category_lines.append("| " + name + " | " + " | ".join(deltas) + " |")
    return (
        report(first)
        + "\n"
        + report(second)
        + "\n"
        + "\n".join(category_lines)
        + "\n\n## Deltas (second minus first)\n\n"
        + "\n".join("- " + line for _, line in sorted(rows))
        + "\n"
    )
