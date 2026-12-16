"""The manual eval cannot broaden its paid allowlist or reset development spending."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.evalkit.cases import Case, load_cases
from hearth.fallback.credits import CreditLedger
from hearth.models import Document
from hearth.policy.gate import PolicyGate
from tests.support.fake_firecrawl import Clock
from tests.support.followups_eval import (
    BudgetedFallback,
    DevelopmentBudget,
    login_refusals,
    options_for,
    protected_urls,
)


async def test_protected_redirect_is_withheld_before_any_paid_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = await budget_at(tmp_path)
    original, final = sorted(protected_urls())[:2]
    document = Document(
        url=original, final_url=final, status="blocked", fetched_at=datetime.now(UTC)
    )
    calls: list[bool] = []

    async def provider(*args: object, **kwargs: object) -> Document:
        calls.append(True)
        return document

    guarded = BudgetedFallback(PolicyGate(Settings()), budget)
    monkeypatch.setattr(guarded.client, "recover", provider)
    try:
        result = await guarded.recover(document)
    finally:
        await guarded.close()
    assert not calls and not budget.state.attempts
    assert result.status == "blocked"
    assert "development_fallback_redirect_withheld" in result.diagnostics.warnings


async def budget_at(tmp_path: Path) -> DevelopmentBudget:
    clock = Clock()
    return await DevelopmentBudget.open(
        tmp_path / "resume.json",
        create_home=lambda: tmp_path / "owned-home",
        ledger_factory=lambda path: CreditLedger(path, clock=clock, sleep=clock.sleep),
    )


async def test_paid_allowlist_requires_exact_protected_case_and_never_retries(
    tmp_path: Path,
) -> None:
    budget = await budget_at(tmp_path)
    url = sorted(protected_urls())[0]
    assert not await budget.claim(url + "/different")
    assert not await budget.claim("https://example-forum.com/blocked")
    assert await budget.claim(url)
    assert not await budget.claim(url)


@pytest.mark.parametrize("spent,allowed", [(10, True), (11, False), (15, False)])
async def test_at_least_five_credits_must_remain_before_any_paid_attempt(
    tmp_path: Path, spent: int, allowed: bool
) -> None:
    budget = await budget_at(tmp_path)
    reservation = await budget.ledger.reserve(20)
    assert reservation is not None
    await budget.ledger.finish(reservation, spent)
    assert await budget.claim(sorted(protected_urls())[0]) is allowed


@pytest.mark.parametrize("unknown", [False, True])
async def test_pending_or_unknown_credit_stops_all_future_paid_attempts(
    tmp_path: Path, unknown: bool
) -> None:
    budget = await budget_at(tmp_path)
    reservation = await budget.ledger.reserve(15)
    assert reservation is not None
    if unknown:
        await budget.ledger.finish(reservation, None)
    url = sorted(protected_urls())[0]
    assert not await budget.claim(url)
    if not unknown:
        await budget.ledger.finish(reservation, 0)
    assert not await budget.claim(sorted(protected_urls())[1])


async def test_resume_reuses_home_and_ledger_after_environment_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = await budget_at(tmp_path)
    url = sorted(protected_urls())[0]
    assert await budget.claim(url)
    reservation = await budget.ledger.reserve(15)
    assert reservation is not None
    await budget.ledger.finish(reservation, 3)  # Charged failures count, independently of Document.
    await budget.complete(url)
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "unrelated-fresh-home"))

    def never_create() -> Path:
        raise AssertionError("A resumed budget attempted to create a fresh home")

    resumed = await DevelopmentBudget.open(
        tmp_path / "resume.json", create_home=never_create, ledger_factory=CreditLedger
    )
    assert resumed.home == budget.home and resumed.ledger.path == budget.ledger.path
    assert not await resumed.claim(url)
    report = await resumed.summary()
    assert report["used"] == 3 and report["attempts"][0]["credits"] == 3


async def test_missing_resumed_ledger_is_refused_instead_of_reset(tmp_path: Path) -> None:
    budget = await budget_at(tmp_path)
    budget.ledger.path.unlink()
    with pytest.raises(ValueError, match="ledger"):
        await DevelopmentBudget.open(tmp_path / "resume.json")


async def test_total_budget_survives_month_rollover(tmp_path: Path) -> None:
    clock = Clock()
    budget = await DevelopmentBudget.open(
        tmp_path / "resume.json",
        create_home=lambda: tmp_path / "owned-home",
        ledger_factory=lambda path: CreditLedger(path, clock=clock, sleep=clock.sleep),
    )
    reservation = await budget.ledger.reserve(15)
    assert reservation is not None
    await budget.ledger.finish(reservation, 11)
    clock.now += 40 * 86400
    assert (await budget.ledger.usage()).used == 0
    assert not await budget.claim(sorted(protected_urls())[0])


async def test_guard_admits_only_its_single_pending_reservation(tmp_path: Path) -> None:
    budget = await budget_at(tmp_path)
    url = sorted(protected_urls())[0]
    assert await budget.claim(url)
    own = await budget.ledger.reserve(15)
    assert own is not None and await budget.admit(url)
    foreign = await budget.ledger.reserve(15)
    assert foreign is not None and not await budget.admit(url)
    await budget.ledger.finish(own, 0)
    await budget.ledger.finish(foreign, 0)
    assert not await budget.claim(sorted(protected_urls())[1])


async def test_seven_calls_exhaust_attempt_allowance_even_when_provider_reports_zero(
    tmp_path: Path,
) -> None:
    budget = await budget_at(tmp_path)
    for _ in range(7):
        reservation = await budget.ledger.reserve(15)
        assert reservation is not None
        await budget.ledger.finish(reservation, 0)
    assert not await budget.claim(sorted(protected_urls())[0])


def test_every_nonprotected_case_explicitly_disables_paid_fallback() -> None:
    allowed = protected_urls()
    cases = load_cases()
    assert len(cases) == 138 and len(allowed) == 7
    for case in cases:
        assert options_for(case, "direct").fallback is False
        assert options_for(case, "fallback").fallback is (case.url in allowed)


def test_saved_refusal_reuse_is_limited_to_exact_login_wall_cases(tmp_path: Path) -> None:
    login = Case(
        id="wall-login", url="https://example-forum.com/login", category="wall", expect="login_wall"
    )
    blocked = Case(
        id="protected-block",
        url="https://example-forum.com/block",
        category="protected",
        expect="blocked",
    )
    directory = tmp_path / "snapshots"
    directory.mkdir()
    for case in (login, blocked):
        document = Document(
            url=case.url, final_url=case.url, status=case.expect, fetched_at=datetime.now(UTC)
        )
        (directory / f"{case.id}.document.json").write_text(
            document.model_dump_json(), encoding="utf-8"
        )
    assert tuple(login_refusals((login, blocked), tmp_path)) == (login.id,)
    (directory / f"{login.id}.document.json").write_text(
        document.model_dump_json(), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="matching saved login"):
        login_refusals((login,), tmp_path)
