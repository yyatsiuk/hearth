"""Paired counts, uncertainty and predeclared wording for the capability run."""

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import sqrt
from statistics import mean, median

from evals.capability.analyze_data import Trial
from evals.neutral.analyze import sign_test


@dataclass(frozen=True)
class Pair:
    both: int
    left: int
    right: int
    neither: int

    @property
    def n(self) -> int:
        return self.both + self.left + self.right + self.neither

    @property
    def p(self) -> float:
        return sign_test(self.left, self.right)

    @property
    def difference(self) -> int:
        return self.left - self.right

    @property
    def counts(self) -> str:
        return f"{self.both + self.left} and {self.both + self.right} of {self.n}"


def pairs(trials: list[Trial], left: str, right: str) -> list[tuple[Trial, Trial]]:
    # Analysis has already checked the planned matrix. Codex can have a smaller frozen draw.
    a = {t.task.id: t for t in trials if t.run.arm == left}
    b = {t.task.id: t for t in trials if t.run.arm == right}
    if len(a) + len(b) != sum(t.run.arm in (left, right) for t in trials):
        raise ValueError("a comparison must use one pass")
    return [(a[i], b[i]) for i in a if i in b]


def compare(trials: list[Trial], left: str, right: str, *, wrong: bool = False) -> Pair:
    target = "WRONG" if wrong else "CORRECT"
    values = Counter(
        (a.grade.outcome == target, b.grade.outcome == target)
        for a, b in pairs(trials, left, right)
    )
    return Pair(values[True, True], values[True, False], values[False, True], values[False, False])


def row_words(pair: Pair) -> str:
    if not pair.n:
        raise ValueError("empty row")
    if pair.p >= 0.05:
        words = "No difference measured"
    elif pair.left < pair.right:
        words = "The built-in tools were ahead"
    elif pair.n == 10 and pair.both + pair.left >= 8 and pair.both + pair.right <= 2:
        words = "hearth read these pages and the built-in tools answered at most two"
    else:
        words = "hearth was ahead"
    return f"{words} ({pair.counts})."


def page_type_counts(trials: list[Trial]) -> Counter[str]:
    """Page-type tags of the random pages, counted once per task through one arm."""
    return Counter(
        tag
        for t in trials
        if t.task.row.startswith("A") and t.run.arm == "cc_hearth"
        for tag in (set(t.task.page_types) or {"unclassified"})
    )


def primary_words(
    pair: Pair, repeat_differences: tuple[int, int], *, page_types: Mapping[str, int]
) -> str:
    reversed_direction = any(d * pair.difference < 0 for d in repeat_differences)
    h, b = pair.both + pair.left, pair.both + pair.right
    sample = f"{pair.n} pages drawn from Python package documentation and Hacker News links"
    if pair.p >= 0.05:
        # The protocol's level wording also gives page-type prevalence in this sample.
        prevalence = ", ".join(f"{tag} {n}" for tag, n in sorted(page_types.items()))
        result = (
            f"On random pages the two were level ({pair.counts}, hearth first)."
            f" Page types among the {pair.n} pages, which can carry several: {prevalence}."
        )
    elif pair.left < pair.right:
        result = f"On {sample}, Claude Code's built-in tools answered more ({b}, hearth {h})."
    else:
        result = f"On {sample}, Claude Code answered more with hearth ({h}, built-in {b})."
    if reversed_direction:
        result += (
            " A core repeat reversed the first-pass difference."
            " On random pages the two were level across passes."
        )
    return result


def shell_words(pair: Pair) -> str:
    h, s = pair.both + pair.left, pair.both + pair.right
    if pair.p >= 0.05:
        return f"Claude Code with a network shell did about as well ({s} of {pair.n}, hearth {h})."
    if pair.left > pair.right:
        return f"hearth answered more than Claude Code with a network shell ({pair.counts})."
    return f"Claude Code with a network shell answered more ({s} of {pair.n}, hearth {h})."


def wrong_words(pair: Pair) -> str:
    h, b = pair.both + pair.left, pair.both + pair.right
    if pair.p < 0.05 and h < b:
        return f"Claude Code gave fewer wrong answers with hearth ({pair.counts})."
    return (
        f"Claude Code gave {h} wrong answers with hearth "
        f"and {b} with its built-in tools, of {pair.n}."
    )


def codex_words(pair: Pair) -> str:
    if pair.p >= 0.05:
        return (
            f"With Codex we measured no difference on random pages ({pair.counts}, hearth first)."
        )
    winner = "hearth" if pair.left > pair.right else "the built-in tools"
    return f"With Codex, {winner} answered more random pages ({pair.counts}, hearth first)."


def wilson(correct: int, total: int) -> tuple[float, float] | None:
    """95% Wilson score interval for an arm's correct proportion."""
    if not total:
        return None
    z = 1.959963984540054
    p = correct / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    radius = z * sqrt(p * (1 - p) / total + z * z / (4 * total**2)) / denominator
    return max(0, center - radius), min(1, center + radius)


def characters(trial: Trial) -> int | None:
    sizes = [c.characters for c in trial.run.calls]
    if None in sizes:
        return None
    return sum(n for n in sizes if n is not None)


def costs(trials: list[Trial], left: str, right: str) -> list[dict[str, object]]:
    matched = [(a, b) for a, b in pairs(trials, left, right) if a.correct and b.correct]
    measurements: dict[str, Callable[[Trial], float | None]] = {
        "calls": lambda t: len(t.run.calls),
        "seconds": lambda t: t.run.seconds,
        "context characters": characters,
        "total tokens": lambda t: t.run.total_tokens,
    }
    rows = []
    for unit, measure in measurements.items():
        # Compare the same tasks for both arms even when only one reports a metric.
        known = [
            (x, y)
            for a, b in matched
            if (x := measure(a)) is not None and (y := measure(b)) is not None
        ]
        for side, arm in enumerate((left, right)):
            values = [v[side] for v in known]
            rows.append(
                {
                    "pair": f"{left}/{right}",
                    "arm": arm,
                    "metric": unit,
                    "both_correct": len(matched),
                    "measured": len(values),
                    "mean": mean(values) if values else None,
                    "median": median(values) if values else None,
                }
            )
    return rows
