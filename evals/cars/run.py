#!/usr/bin/env python3
"""Score Hearth's car research panel against distinct replay or live evidence."""

import argparse
import asyncio
import json
from collections import Counter
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass, replace
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Literal, cast

from checks import grade_checks, unpriced_iaa_replay
from gold import Assertion, grade_gold
from methodology import variants, verify_variant
from offer_replay import offer_part
from panel import (
    FAMILY,
    PLAN,
    Case,
    Probe,
    check_addresses,
    load_panel,
    load_probes,
    route_key,
    source_key,
)
from replay import ReplayReader, research_path
from transport import LiveBudget, Read, no_transport

from hearth.cars.contracts import Provider
from hearth.cars.registry import providers
from hearth.cars.render import render
from hearth.daemon.offer_cars import read_part

Outcome = Literal["answered", "partial", "source unavailable", "wrong"]
_UNPRICED_IAA = "IAA's dated fixture has no bid; the card cannot be shown as an offer."


@dataclass(frozen=True, slots=True)
class Result:
    id: str
    outcome: Outcome
    checks: dict[str, str]
    gold: tuple[Assertion, ...]
    answer_families: tuple[str, ...]
    coverage: tuple[tuple[str, str], ...]
    notes: tuple[str, ...] = ()

    @property
    def failed(self) -> bool:
        return self.outcome == "wrong" or any(a.status == "missing" for a in self.gold)


def _status(checks: dict[str, str], gold: tuple[Assertion, ...], *, rows: int) -> Outcome:
    if "fail" in checks.values() or any(field.status == "fail" for field in gold):
        return "wrong"
    if not rows:
        return "source unavailable"
    if any(field.status in {"pending", "missing"} for field in gold):
        return "partial"
    return "answered"


async def _grade(
    case: Case,
    probes: dict[str, Probe],
    families: tuple[Provider, ...],
    reader: ReplayReader | LiveBudget,
    *,
    through_offers: bool = False,
) -> Result:
    live = isinstance(reader, LiveBudget)
    synthetic = isinstance(reader, ReplayReader) and reader.captures is None
    mark = len(reader.attempts)
    q = case.query()
    if isinstance(reader, ReplayReader):
        reader.query = q
    routed = offer_part(q) if through_offers else None
    report = (
        await read_part(routed[1], lambda _: reader, families)
        if routed
        else await research_path()(q, reader, families=families)
    )
    attempts = tuple(reader.attempts[mark:])
    checks = grade_checks(case, report, render(report, q), attempts, synthetic=synthetic, live=live)
    gold = grade_gold(case, report, probes, attempts, live=live)
    unpriced_iaa = synthetic and unpriced_iaa_replay(case, report)
    if unpriced_iaa:
        # The dated IAA fixture has no bid. Partial observed facts cannot become a priced offer.
        gold = tuple(
            replace(item, status="pending") if item.status == "missing" else item for item in gold
        )
    outcome = _status(dict(checks), gold, rows=len(report.rows))
    if outcome == "source unavailable" and any(
        c.status in {"ok", "partial", "empty"} for c in report.coverage
    ):
        outcome = "partial"
    known = {provider.key for provider in families}
    notes = tuple(
        f"missing provider {probe}" for probe in case.sources if source_key(probe) not in known
    ) + tuple(
        f"{attempt.target.source}: {attempt.reason}"
        for attempt in attempts
        if attempt.doc is None and attempt.reason
    )
    if unpriced_iaa:
        notes += (_UNPRICED_IAA,)
    if through_offers:
        notes += (f"Offer route: {routed[0] if routed else 'legacy selector'}.",)
    answer = (
        tuple(
            sorted(
                {
                    FAMILY.get(ref.source, ref.source)
                    for row in report.rows
                    for c in row.claims
                    for ref in c.refs
                }
            )
        )
        if outcome in {"answered", "partial"}
        else ()
    )
    coverage = tuple((item.source, item.status) for item in report.coverage)
    return Result(case.id, outcome, dict(checks), gold, answer, coverage, notes)


def _options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--panel", type=Path, default=PLAN / "questions.yaml")
    parser.add_argument("--probes", type=Path)
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--only", action="append", metavar="Cnn")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable scores")
    parser.add_argument(
        "--offers", action="store_true", help="Replay through exact offers equivalents"
    )
    options = parser.parse_args()
    if options.live and (options.captures or not options.only):
        parser.error("--live requires one or more --only Cnn selections and no --captures")
    if options.captures and not options.captures.is_dir():
        parser.error("--captures must identify an existing directory")
    if options.offers and not options.offline:
        parser.error("--offers requires --offline")
    return options


def _live_reader(cases: tuple[Case, ...]) -> LiveBudget:
    # This entry point must return the brief-08 constrained original-public reader.
    # Fail closed on intermediate branches; ordinary scrape can try recovery.
    if find_spec("hearth.cars.reader") is None:
        raise SystemExit("Live evaluation requires the brief-08 constrained reader")
    module = import_module("hearth.cars.reader")
    reader = getattr(module, "eval_reader", None)
    if not callable(reader):
        raise SystemExit("Integration reader must export async eval_reader(ReadTarget) -> Document")
    allowed = {
        route_key(url): (source_key(probe), source_key(probe))
        for case in cases
        for probe, url in case.sources.items()
    }
    return LiveBudget(cast(Read, reader), allowed)


async def _collect(
    cases: tuple[Case, ...],
    probes: dict[str, Probe],
    families: tuple[Provider, ...],
    reader: ReplayReader | LiveBudget,
    *,
    through_offers: bool = False,
) -> tuple[Result, ...]:
    results: list[Result] = []
    for case in cases:
        try:
            results.append(
                await _grade(case, probes, families, reader, through_offers=through_offers)
            )
        except Exception as exc:
            # A bad capture or parser error must not skip later cases or print page text.
            results.append(
                Result(
                    case.id,
                    "wrong",
                    {},
                    (),
                    (),
                    (),
                    (f"Read or grading error ({type(exc).__name__})",),
                )
            )
    return tuple(results)


def _show(
    label: str,
    results: tuple[Result, ...],
    variation_json: list[dict[str, object]],
    problems: list[str],
    *,
    json_output: bool,
) -> None:
    totals = Counter(result.outcome for result in results)
    coverage = Counter(family for result in results for family in result.answer_families)
    if json_output:
        print(
            json.dumps(
                {
                    "mode": label,
                    "totals": totals,
                    "family_answer_coverage": coverage,
                    "cases": [asdict(result) for result in results],
                    "methodology": variation_json,
                    "problems": problems,
                },
                indent=2,
            )
        )
        return
    print(f"{label}: {len(results)} cases")
    for result in results:
        assertions = Counter(item.status for item in result.gold)
        stats = " ".join(f"{name}={state}" for name, state in result.checks.items())
        print(f"{result.id} | {result.outcome} | gold {dict(assertions)} | {stats}")
        for assertion in result.gold:
            if assertion.status != "pass":
                detail = f" ({assertion.observed})" if assertion.observed else ""
                print(f"  {assertion.probe}/{assertion.field}: {assertion.status}{detail}")
        for note in result.notes:
            print(f"  {note}")
    for item in variation_json:
        print(f"{item['id']} | gold {item['passed']} pass, {item['failed']} fail")
    for problem in problems:
        print(f"  {problem}")
    print(f"Outcomes: {dict(totals)}")
    print(f"Family answer coverage: {dict(coverage)}")


def main() -> int:
    options = _options()
    panel_path: Path = options.panel
    if panel_path == Path("plans/cars/questions.yaml") and not panel_path.exists():
        panel_path = PLAN / "questions.yaml"
    panel = load_panel(panel_path)
    probes = load_probes(options.probes or panel_path.with_name("probes.tsv"))
    check_addresses(panel, probes)
    cases = tuple(case for case in panel.questions if not options.only or case.id in options.only)
    if not cases or (options.only and {case.id for case in cases} != set(options.only)):
        raise SystemExit("--only must name case IDs in this panel")
    label = (
        "live observation"
        if options.live
        else ("authorized capture replay" if options.captures else "dated synthetic replay")
    )
    context: AbstractContextManager[list[str]] = (
        no_transport() if options.offline else nullcontext([])
    )
    with context as network_attempts:
        installed = providers()
        reader = _live_reader(cases) if options.live else ReplayReader(probes, options.captures)
        results = asyncio.run(
            _collect(cases, probes, installed, reader, through_offers=options.offers)
        )
        variation_json = [
            {
                "id": variation.id,
                "passed": len(variation.passed),
                "failed": len(variation.failed) + int(not verify_variant(case, variation, ())),
                "excluded": variation.report.excluded,
                "included": variation.included,
            }
            for case in cases
            if case.id in {"C16", "C17"} and options.offline
            for variation in variants(case, probes)
        ]
    problems = _problems(results, reader, network_attempts, live=options.live)
    _show(label, results, variation_json, problems, json_output=options.json)
    return int(
        bool(problems)
        or any(result.failed for result in results)
        or any(item["failed"] for item in variation_json)
    )


def _problems(
    results: tuple[Result, ...],
    reader: ReplayReader | LiveBudget,
    network_attempts: list[str],
    *,
    live: bool,
) -> list[str]:
    problems = list(network_attempts)
    if isinstance(reader, ReplayReader):
        if reader.missing:
            problems.extend(dict.fromkeys(reader.missing))
    else:
        problems.extend(reader.violations)
    if not live and any(
        result.outcome == "source unavailable"
        or (
            _UNPRICED_IAA not in result.notes
            and any(item.status == "pending" for item in result.gold)
        )
        for result in results
    ):
        problems.append("Panel incomplete: unavailable evidence or unevaluated gold remains")
    return problems


if __name__ == "__main__":
    raise SystemExit(main())
