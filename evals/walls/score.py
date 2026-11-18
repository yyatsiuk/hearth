"""Score only the measured subset; engine quotes are weak ground truth."""

import argparse
import math
import re
import statistics
from collections import Counter
from pathlib import Path

from evals.walls.data import (
    GROUPS,
    Row,
    load,
    read_manifest,
    split_of,
    timed_out,
    validate_case_hashes,
)

SHELL_MARKS = (
    "just a moment",
    "verify you are human",
    "verifying you are human",
    "checking your browser",
    "enable javascript and cookies to continue",
    "attention required",
    "access denied",
    "request blocked",
    "unusual traffic",
    "are you a robot",
    "complete the security check",
    "press & hold",
    "press and hold",
    "captcha",
    "sign in to continue",
    "log in to continue",
    "please enable cookies",
    "pardon our interruption",
    "you have been blocked",
)
GOOD = {"wall": "recovered", "control": "kept", "refusal": "correct"}
NOT_RUN = {"no_answer", "policy_excluded", "cancelled"}


def sign_test(gains: int, losses: int) -> float:
    """Two-sided exact binomial sign test on discordant pairs, without approximation."""
    n, k = gains + losses, min(gains, losses)
    if n == 0:
        return 1.0
    return float(min(1.0, (2 * sum(math.comb(n, i) for i in range(k + 1))) / 2**n))


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def found(needle: str, grams: set[tuple[str, ...]], share: float = 0.6) -> bool:
    """Preserve the original fraction of three-word runs found in the page."""
    tokens = words(needle)
    runs = [tuple(tokens[i : i + 3]) for i in range(len(tokens) - 2)]
    return bool(runs) and sum(run in grams for run in runs) / len(runs) >= share


def is_shell(text: str, word_count: int) -> bool:
    marks = sum(mark in text.lower() for mark in SHELL_MARKS)
    # Long articles can discuss CAPTCHA; these are the research harness thresholds.
    return (marks >= 1 and word_count < 400) or (marks >= 3 and word_count < 1500)


def judge(case: Row, result: Row | None) -> str:  # noqa: PLR0911 - distinct scoring outcomes
    if (
        result is None
        or not isinstance(result.get("status"), str)
        or not result["status"]
        or result["status"] in NOT_RUN
        or result.get("cached")
        or result.get("tier") == "cache"
        or not isinstance(result.get("markdown", ""), str)
        or (result.get("status") == "ok" and "markdown" not in result)
    ):
        return "not run"
    if timed_out(result):
        return "timeout"  # An attempted read, but not a reader-reported refusal.
    ok = result["status"] == "ok"
    if case["group"] == "refusal":
        return "false page" if ok else "correct"
    if not ok:
        return "reported failure"
    text = result.get("markdown", "")
    count = len(text.split())
    if is_shell(text, count):
        return "shell"
    page_words = words(text)
    grams = {tuple(page_words[i : i + 3]) for i in range(len(page_words) - 2)}
    if case["group"] == "control":
        hits = sum(found(needle, grams, 0.7) for needle in case["needles"])
        return "kept" if hits >= 2 else "lost text"
    if count < 150:
        return "too short"
    return "recovered" if any(found(quote, grams) for quote in case["quotes"]) else "no quote found"


def paired(cases: list[Row], before: dict[str, Row], after: dict[str, Row], group: str) -> Row:
    pairs = []
    for case in cases:
        if case["group"] != group:
            continue
        left, right = judge(case, before.get(case["id"])), judge(case, after.get(case["id"]))
        if "not run" not in (left, right):
            pairs.append((left == GOOD[group], right == GOOD[group]))
    return {
        "paired": len(pairs),
        "before": sum(a for a, _ in pairs),
        "after": sum(b for _, b in pairs),
        "gains": sum(b and not a for a, b in pairs),
        "losses": sum(a and not b for a, b in pairs),
    }


def latency(cases: list[Row], results: dict[str, Row], group: str) -> Row:
    """Include completed attempts (even crashes/timeouts); exclude unattempted policy rows."""
    times = sorted(
        row["ms"]
        for case in cases
        if case["group"] == group
        and (row := results.get(case["id"])) is not None
        and row.get("status") != "policy_excluded"
        and isinstance(row.get("ms"), (int, float))
        and math.isfinite(row["ms"])
        and row["ms"] >= 0
    )
    return {
        "attempts": len(times),
        "median_ms": statistics.median(times) if times else None,
        "p90_ms": times[math.ceil(0.9 * len(times)) - 1] if times else None,
    }


def _comparison(cases: list[Row], before: dict[str, Row], after: dict[str, Row]) -> None:
    for group in GROUPS:
        stats = paired(cases, before, after, group)
        p = sign_test(stats["gains"], stats["losses"])
        print(
            f"{group}: {stats['paired']} valid pairs; {stats['before']} -> {stats['after']} "
            f"{GOOD[group]}; gained {stats['gains']}, lost {stats['losses']}; "
            f"exact sign-test p={p:.6g}"
        )
    for outcome in ("shell", "false page"):
        new = [
            c["id"]
            for c in cases
            if judge(c, after.get(c["id"])) == outcome
            and judge(c, before.get(c["id"])) not in {"not run", outcome}
        ]
        print(f"new {outcome}s on valid pairs: {len(new)} {new}")


def _summary(cases: list[Row], results: dict[str, Row]) -> None:
    for group in GROUPS:
        selected = [c for c in cases if c["group"] == group]
        tally = Counter(judge(c, results.get(c["id"])) for c in selected)
        ran = len(selected) - tally["not run"]
        print(
            f"{group}: {tally[GOOD[group]]}/{ran} {GOOD[group]}; "
            f"selected {len(selected)}, not run {tally['not run']}; {dict(tally)}"
        )
        timing = latency(cases, results, group)
        if timing["attempts"]:
            print(
                f"  latency on {timing['attempts']} attempts: "
                f"median {timing['median_ms'] / 1000:.3f}s, p90 {timing['p90_ms'] / 1000:.3f}s"
            )


def _selected_ids(
    path: Path, cases: dict[str, Row], results: dict[str, Row], *, allow_legacy: bool = False
) -> set[str]:
    if set(results) - cases.keys():
        raise ValueError("Result case content is missing from the source")
    if not path.exists():
        if any("case_hash" in row for row in results.values()):
            raise ValueError("Fingerprinted results require their manifest")
        print("Warning: no manifest; imported result case identity is unverified.")
        return set(results)
    manifest = read_manifest(path)
    selected = set(manifest["selected_case_ids"])
    if selected - cases.keys():
        raise ValueError("Selected case content is missing from the source")
    if set(results) - selected:
        raise ValueError("Results contain ids outside their manifest selection")
    if manifest["version"] == 1:
        if not allow_legacy:
            raise ValueError(
                "Legacy manifest has no case fingerprints; "
                "use --allow-unverified-legacy only with a known unchanged source"
            )
        print("Warning: legacy manifest; selected case content cannot be verified retrospectively.")
    else:
        validate_case_hashes(manifest, cases)
        if any(
            row.get("case_hash") != manifest["case_hashes"][key] for key, row in results.items()
        ):
            raise ValueError("Result case content fingerprint differs from its manifest")
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--manifest", type=Path, help="defaults to results' sibling manifest.json")
    parser.add_argument(
        "--allow-unverified-legacy",
        action="store_true",
        help="score a v1 manifest with a warning; never overrides v2 hash checks",
    )
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    parser.add_argument("--public-only", action="store_true")
    parser.add_argument("--show-failures", action="store_true")
    args = parser.parse_args()
    results = load(args.results)
    before = load(args.compare) if args.compare else {}
    source = load(args.cases)
    manifest_path = args.manifest or args.results.parent / "manifest.json"
    if args.manifest and not manifest_path.exists():
        raise ValueError("The requested manifest does not exist")
    selected_ids = _selected_ids(
        manifest_path, source, results, allow_legacy=args.allow_unverified_legacy
    )
    if args.compare:
        before_ids = _selected_ids(
            args.compare.parent / "manifest.json",
            source,
            before,
            allow_legacy=args.allow_unverified_legacy,
        )
        if not manifest_path.exists():
            selected_ids |= before_ids
    cases = [
        c
        for c in source.values()
        if c["id"] in selected_ids
        and (args.split == "all" or split_of(c["host"]) == args.split)
        and (not args.public_only or c["source"] == "public")
    ]
    print(f"Selected subset: {len(cases)} cases on {len({c['host'] for c in cases})} hosts.")
    if args.compare:
        _comparison(cases, before, results)
    _summary(cases, results)
    if args.show_failures:
        for case in cases:
            verdict = judge(case, results.get(case["id"]))
            if verdict not in {*GOOD.values(), "not run"}:
                print(f"  {case['id']}: {verdict}")
    print(
        "Caution: quote matching is weak ground truth; host/page sampling limits coverage. "
        "These are subset denominators, not full-dataset recovery rates. "
        "The sign test treats pages as pairs; pages on one host are correlated."
    )


if __name__ == "__main__":
    main()
