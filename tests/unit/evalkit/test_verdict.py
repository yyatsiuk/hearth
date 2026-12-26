"""`hearth eval check`: a short verdict against the accepted run."""

from hearth.evalkit.report import Run, verdict
from hearth.evalkit.score import CaseScore


def row(identifier: str, **values: object) -> CaseScore:
    base: dict[str, object] = {
        "id": identifier,
        "category": "docs",
        "fingerprint": "f",
        "expect": "ok",
        "status": "ok",
        "status_ok": True,
        "recall": 1.0,
        "noise": 0.0,
        "structure": 1.0,
        "words": 500,
        "ms": 10,
    }
    return CaseScore.model_validate(base | values)


ACCEPTED = Run(label="accepted", results=(row("a"), row("b"), row("c"), row("d", recall=0.5)))


def test_an_unchanged_run_passes_in_two_lines() -> None:
    text, ok = verdict(ACCEPTED, Run(label="new", results=ACCEPTED.results))
    assert ok and text.splitlines()[-1] == "Verdict: OK"
    assert "Checked 4 of 4 cases" in text and len(text.splitlines()) == 2


def test_lost_content_and_code_made_failures_are_regressions() -> None:
    current = Run(
        label="new",
        results=(
            row("a", recall=0.75, missing_needles=("the lost sentence",)),
            row("b", status="not_found", status_ok=False, block_kind="error_page", words=0),
            row("c"),
            row("d", recall=1.0),
        ),
    )
    text, ok = verdict(ACCEPTED, current)
    assert not ok and text.splitlines()[-1] == "Verdict: REGRESSED"
    assert "a: recall 100.0% → 75.0%" in text and "the lost sentence" in text
    assert "b: status ok → not_found (error_page)" in text
    assert "Improved (1): d" in text


def test_a_site_refusing_the_capture_is_reported_but_is_not_a_code_regression() -> None:
    current = Run(
        label="new",
        results=(
            row("a", status="blocked", status_ok=False, block_kind="rate_limited", words=0),
            row("b"),
            row("c"),
            row("d", recall=0.5),
        ),
    )
    text, ok = verdict(ACCEPTED, current)
    assert ok and "Blocked at capture (1): a (rate_limited)" in text
    assert text.splitlines()[-1] == "Verdict: OK"


def test_a_partial_run_is_checked_only_for_the_cases_it_ran() -> None:
    text, ok = verdict(ACCEPTED, Run(label="new", results=(row("c"),)))
    assert ok and "Checked 1 of 4 cases" in text


def test_a_refused_page_that_now_reads_is_reported_but_is_not_a_regression() -> None:
    accepted = Run(
        label="accepted",
        results=(row("a", expect="blocked", status="blocked", block_kind="http_403", words=0),),
    )
    current = Run(label="new", results=(row("a", expect="blocked", status_ok=False),))
    text, ok = verdict(accepted, current)
    assert ok and "Now readable (1): a" in text
    assert text.splitlines()[-1] == "Verdict: OK"


def test_a_case_whose_expectation_was_changed_is_judged_by_the_new_one() -> None:
    accepted = Run(
        label="accepted",
        results=(row("a", expect="unsupported", status="unsupported", words=0),),
    )
    text, ok = verdict(accepted, Run(label="new", results=(row("a"),)))
    assert ok and "Expectation changed (1): a" in text

    for missed in (
        row("a", status="error", status_ok=False, words=0),
        row("a", recall=0.5, missing_needles=("the picture",)),
    ):
        text, ok = verdict(accepted, Run(label="new", results=(missed,)))
        assert not ok and "- a: status unsupported → " in text
