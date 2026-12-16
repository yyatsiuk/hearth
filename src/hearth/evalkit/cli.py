"""Standalone Typer app, also mounted by the service track as `hearth eval`."""

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from hearth.config import paths
from hearth.evalkit.baselines import firecrawl
from hearth.evalkit.cases import Case, load_cases, select
from hearth.evalkit.provenance import verify_run
from hearth.evalkit.report import (
    acceptance_errors,
    ratchet_errors,
    reconcile_cases,
    report,
    verdict,
)
from hearth.evalkit.report import compare as compare_runs
from hearth.evalkit.runner import capture_cases, new_run_dir, read_run, run_cases, score_outputs
from hearth.system.files import replace

eval_app = typer.Typer(help="Capture, score and compare extraction quality.", no_args_is_help=True)
Only = Annotated[list[str] | None, typer.Option("--only")]
CategoryOption = Annotated[str | None, typer.Option("--category")]
CasesDir = Annotated[Path, typer.Option("--cases-dir")]
PublicHTML = Annotated[
    bool, typer.Option("--public-html", help="Use identified HTTP for ordinary public HTML cases.")
]


def _cases(directory: Path, only: list[str] | None, category: str | None) -> tuple[Case, ...]:
    try:
        return select(load_cases(directory), tuple(only or ()), category)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@eval_app.command("capture")
def capture_command(
    only: Only = None,
    category: CategoryOption = None,
    cases_dir: CasesDir = Path("evals/cases"),
    public_html: PublicHTML = False,
) -> None:
    cases = _cases(cases_dir, only, category)
    docs = asyncio.run(capture_cases(cases, public_html=public_html))
    for case, doc in zip(cases, docs, strict=True):
        typer.echo(f"{case.id}: {doc.status}, {doc.stats.words} words")


@eval_app.command("run")
def run_command(  # noqa: PLR0913 - independent Typer options
    *,
    offline: bool = False,
    live: bool = False,
    public_html: PublicHTML = False,
    label: str | None = None,
    only: Only = None,
    category: CategoryOption = None,
    cases_dir: CasesDir = Path("evals/cases"),
    reuse_blocked: Annotated[
        bool,
        typer.Option(
            "--reuse-blocked-captures",
            help="Carry blocked captures into this loop without retrying",
        ),
    ] = False,
) -> None:
    if offline == live:
        raise typer.BadParameter("Choose exactly one of --offline or --live")
    if public_html and (offline or reuse_blocked):
        raise typer.BadParameter("--public-html requires a fresh --live run")
    run, directory = asyncio.run(
        run_cases(
            _cases(cases_dir, only, category),
            offline=offline,
            label=label or ("offline" if offline else "live"),
            reuse_blocked=reuse_blocked,
            public_html=public_html,
        )
    )
    typer.echo(report(run))
    typer.echo(f"Run: {directory}")


@eval_app.command("score")
def score_command(
    outputs: Annotated[Path, typer.Option("--outputs")],
    label: Annotated[str, typer.Option("--label")] = "external",
    cases_dir: CasesDir = Path("evals/cases"),
) -> None:
    run = score_outputs(_cases(cases_dir, None, None), outputs, label)
    directory = new_run_dir(paths().evals, label)
    run.save(directory)
    typer.echo(report(run))
    typer.echo(f"Run: {directory}")


@eval_app.command("compare")
def compare_command(first: Path, second: Path, cases_dir: CasesDir = Path("evals/cases")) -> None:
    cases = _cases(cases_dir, None, None)
    typer.echo(compare_runs(read_run(first, cases), read_run(second, cases)))


@eval_app.command("check")
def check_command(
    run: Annotated[
        Path | None, typer.Argument(help="Run directory (default: the latest run)")
    ] = None,
    cases_dir: CasesDir = Path("evals/cases"),
) -> None:
    """Short verdict of a run against evals/accepted.json; exits 1 on a regression."""
    cases = _cases(cases_dir, None, None)
    runs = sorted((paths().evals / "runs").glob("*/results.json"))
    if run is None and not runs:
        raise typer.BadParameter("No eval run found; run `hearth eval run --offline` first")
    directory = run or runs[-1].parent
    try:
        text, ok = verdict(
            read_run(cases_dir.parent / "accepted.json", cases), read_run(directory, cases)
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Run: {directory}")
    typer.echo(text)
    if not ok:
        raise typer.Exit(1)


@eval_app.command("accept")
def accept_command(
    run: Path,
    cases_dir: CasesDir = Path("evals/cases"),
    init: Annotated[
        bool, typer.Option("--init", help="Explicitly initialize a missing ratchet")
    ] = False,
    previous_cases: Annotated[
        Path | None,
        typer.Option(
            "--previous-cases",
            help="Reconcile maintainer case changes, preserving existing score floors",
        ),
    ] = None,
) -> None:
    cases = _cases(cases_dir, None, None)
    try:
        manifest = verify_run(run, cases)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    # The manifest identifies inputs and untouched outputs; scores are always recomputed.
    current = score_outputs(cases, run / "outputs", manifest.label)
    if failures := acceptance_errors(cases, current):
        raise typer.BadParameter("\n".join(failures))
    accepted = cases_dir.parent / "accepted.json"
    if not accepted.exists() and not init:
        raise typer.BadParameter("No ratchet exists; use --init to initialize it explicitly")
    if accepted.exists() and init:
        raise typer.BadParameter("--init cannot replace an existing ratchet")
    if accepted.exists():
        previous = read_run(accepted, cases)
        if previous_cases is not None:
            try:
                previous = reconcile_cases(previous, load_cases(previous_cases), cases)
            except ValueError as exc:
                raise typer.BadParameter(str(exc)) from exc
        failures = ratchet_errors(previous, current)
        if failures:
            raise typer.BadParameter("\n".join(failures))
    temporary = accepted.with_suffix(".json.tmp")
    temporary.write_text(current.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    replace(temporary, accepted)
    typer.echo(f"Accepted {current.label}: {accepted}")


@eval_app.command("baseline")
def baseline_command(
    system: Annotated[str, typer.Option("--system")] = "firecrawl",
    max_credits: Annotated[int, typer.Option("--max-credits", min=1)] = 1,
    cases_dir: CasesDir = Path("evals/cases"),
) -> None:
    if system != "firecrawl":
        raise typer.BadParameter("Only firecrawl is implemented")
    firecrawl(_cases(cases_dir, None, None), paths().evals / "baselines" / "firecrawl", max_credits)
