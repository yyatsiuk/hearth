"""Manual eval: --mode direct|fallback --saved-captures PATH.

A fixed resume record reuses one home and production ledger across modes/restarts.
The sole provider override is a development spend guard around FirecrawlClient.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import TypeAdapter

from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, Settings
from hearth.config.fallback import FirecrawlSettings
from hearth.config.policy_files import machine_policy_path
from hearth.engine import Engine
from hearth.engine.result import ScrapeResult
from hearth.evalkit.cases import Case, load_cases
from hearth.evalkit.provenance import finish_run
from hearth.evalkit.report import Run
from hearth.evalkit.runner import _save_capture, _write_output, new_run_dir
from hearth.fallback.credits import CreditLedger
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.models import Document, Frozen, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from hearth.system.locks import try_lock

LIMIT, MARGIN, CALL_LIMIT = 15, 5, 7
RECORD = Path.home() / ".hearth/evals/followups-2/development.json"
log = logging.getLogger(__name__)


def protected_urls() -> frozenset[str]:
    cases = TypeAdapter(tuple[Case, ...]).validate_python(
        yaml.safe_load(Path("evals/cases/protected.yaml").read_text(encoding="utf-8"))
    )
    return frozenset(case.url for case in cases)


class Attempt(Frozen):
    url: str
    prior_ids: tuple[str, ...]
    prior_used: int
    credits: int | None = None
    complete: bool = False


class Resume(Frozen):
    home: Path
    used: int = 0
    calls: int = 0
    attempts: tuple[Attempt, ...] = ()
    stopped: str | None = None


class Charge(Frozen):
    id: str
    state: str
    reported: int | None
    estimate: int


def _new_home() -> Path:
    return Path(tempfile.mkdtemp(prefix="ht-followups-eval-", dir="/tmp"))


class DevelopmentBudget:
    def __init__(self, record: Path, state: Resume, ledger: CreditLedger) -> None:
        self.record, self.state, self.ledger = record, state, ledger
        self.home, self.allowed = state.home, protected_urls()

    @classmethod
    async def open(
        cls,
        record: Path,
        *,
        create_home: Callable[[], Path] = _new_home,
        ledger_factory: Callable[[Path], CreditLedger] = CreditLedger,
    ) -> DevelopmentBudget:
        exists = await asyncio.to_thread(record.exists)
        state = (
            Resume.model_validate_json(await asyncio.to_thread(record.read_text))
            if exists
            else None
        )
        if state is not None and not (state.home / "cache.db").is_file():
            raise ValueError("Resumed ledger is missing; refusing a fresh budget")
        state = state or Resume(home=create_home().resolve())
        result = cls(record, state, ledger_factory(state.home / "cache.db"))
        await result._charges()
        result._save(state)
        return result

    def _save(self, state: Resume) -> None:
        self.record.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.record.with_suffix(".tmp")
        temporary.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.record)
        self.state = state

    def _rows(self) -> tuple[Charge, ...]:
        with closing(sqlite3.connect(self.ledger.path.as_uri() + "?mode=ro", uri=True)) as db:
            return tuple(
                Charge(id=row[0], state=row[1], reported=row[2], estimate=row[3])
                for row in db.execute(
                    "SELECT id, state, reported, estimate FROM firecrawl_credit_calls"
                )
            )

    async def _charges(self) -> tuple[Charge, ...]:
        await self.ledger.usage()  # Reconcile production state; read totals across every UTC month.
        rows = await asyncio.to_thread(self._rows)
        if sum(row.reported or 0 for row in rows) < self.state.used or len(rows) < self.state.calls:
            raise ValueError("Ledger history decreased; refusing a reset development budget")
        return rows

    def _safe(self, rows: tuple[Charge, ...], own: Attempt | None = None) -> bool:
        unresolved = [row for row in rows if row.state != "settled"]
        own_pending = (
            own is not None
            and len(unresolved) == 1
            and unresolved[0].state == "pending"
            and unresolved[0].id not in own.prior_ids
        )
        if unresolved and not own_pending:
            self._save(self.state.model_copy(update={"stopped": "Unresolved provider accounting"}))
        return (
            self.state.stopped is None and LIMIT - sum(row.reported or 0 for row in rows) >= MARGIN
        )

    async def claim(self, url: str) -> bool:
        rows = await self._charges()
        if (
            not self._safe(rows)
            or url not in self.allowed
            or any(attempt.url == url for attempt in self.state.attempts)
            or len(self.state.attempts) >= CALL_LIMIT
            or len(rows) >= CALL_LIMIT
        ):
            return False
        used = sum(row.reported or 0 for row in rows)
        attempt = Attempt(url=url, prior_ids=tuple(row.id for row in rows), prior_used=used)
        self._save(
            self.state.model_copy(
                update={
                    "used": used,
                    "calls": len(rows),
                    "attempts": (*self.state.attempts, attempt),
                }
            )
        )
        return True

    async def admit(self, url: str) -> bool:
        attempt = next(item for item in self.state.attempts if item.url == url)
        rows = await self._charges()
        safe = self._safe(rows, attempt)
        return (
            safe
            and not attempt.complete
            and len(rows) <= len(attempt.prior_ids) + 1
            and len(rows) <= CALL_LIMIT
        )

    async def complete(self, url: str) -> None:
        rows = await self._charges()
        self._safe(rows)
        used = sum(row.reported or 0 for row in rows)
        attempts = tuple(
            item.model_copy(
                update={
                    "complete": True,
                    "credits": None
                    if any(row.state != "settled" for row in rows)
                    else used - item.prior_used,
                }
            )
            if item.url == url
            else item
            for item in self.state.attempts
        )
        self._save(
            self.state.model_copy(update={"used": used, "calls": len(rows), "attempts": attempts})
        )

    async def summary(self) -> dict[str, Any]:
        rows = await self._charges()
        return {
            "limit": LIMIT,
            "minimum_remaining": MARGIN,
            "call_limit": CALL_LIMIT,
            "ledger": str(self.ledger.path),
            "resume": str(self.record),
            "used": sum(row.reported or 0 for row in rows),
            "calls": len(rows),
            "reserved": sum(row.estimate for row in rows if row.state != "settled"),
            "unknown": sum(row.state == "unknown" for row in rows),
            "stopped": self.state.stopped,
            "attempts": [item.model_dump(mode="json") for item in self.state.attempts],
        }


class BudgetedFallback:
    def __init__(self, gate: PolicyGate, budget: DevelopmentBudget) -> None:
        self.budget = budget
        self.client = FirecrawlClient(gate.settings.fallback.firecrawl, budget.ledger, gate=gate)

    async def recover(
        self,
        document: Document,
        *,
        timeout_s: float = 30,
        admit: Callable[[], Awaitable[bool]] | None = None,
    ) -> Document:
        redirected = document.url != document.final_url
        if (
            redirected
            or document.final_url not in self.budget.allowed
            or not await self.budget.claim(document.url)
        ):
            return document.model_copy(
                update={
                    "diagnostics": document.diagnostics.model_copy(
                        update={
                            "warnings": (
                                *document.diagnostics.warnings,
                                "development_fallback_redirect_withheld"
                                if redirected
                                else "development_fallback_withheld",
                            )
                        }
                    )
                }
            )

        async def guarded() -> bool:
            return (admit is None or await admit()) and await self.budget.admit(document.url)

        try:
            return await self.client.recover(document, timeout_s=timeout_s, admit=guarded)
        finally:
            await asyncio.shield(self.budget.complete(document.url))

    async def close(self) -> None:
        await self.client.close()


def login_refusals(cases: tuple[Case, ...], source: Path) -> dict[str, Document]:
    result = {}
    for case in cases:
        if case.expect == "login_wall":
            document = Document.model_validate_json(
                (source / "snapshots" / f"{case.id}.document.json").read_text(encoding="utf-8")
            )
            if document.url != case.url or document.status != "login_wall":
                raise ValueError(f"Missing matching saved login refusal for {case.id}")
            result[case.id] = document
    return result


def options_for(case: Case, mode: str) -> ScrapeOptions:
    return ScrapeOptions(fresh=True, fallback=(mode == "fallback" and case.url in protected_urls()))


@contextmanager
def run_lock() -> Iterator[None]:
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    with RECORD.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        if not try_lock(lock):
            raise BlockingIOError("another followups run holds the lock")
        yield


def configure(home: Path) -> Settings:
    policy = home / "policy.toml"
    if not policy.exists():
        source, required = machine_policy_path()
        if source.is_file():
            shutil.copyfile(source, policy)
        elif required:
            raise ValueError("Required machine policy is missing")
        else:
            policy.write_text("", encoding="utf-8")
    (home / "config.toml").write_text(
        "[policy_defaults]\ndefault_max_concurrency=2\ndefault_min_interval_s=1.0\n"
        '[fallback.firecrawl]\nenabled=false\ncredentials="firecrawl-cli"\nmonthly_credit_cap=15\n',
        encoding="utf-8",
    )
    os.environ.update(HEARTH_HOME=str(home), HEARTH_POLICY_FILE=str(policy))
    return Settings(
        policy_defaults=PolicySettings(default_max_concurrency=2, default_min_interval_s=1),
        fallback={"firecrawl": FirecrawlSettings(monthly_credit_cap=LIMIT)},
        routing={"scrape": "direct", "batch": "direct", "crawl": "direct", "eval": "direct"},
        egress={},
    )


async def run(mode: Literal["direct", "fallback"], source: Path) -> Path:
    cases = load_cases()
    reused = login_refusals(cases, source)  # Validate every login refusal before any engine fetch.
    budget = await DevelopmentBudget.open(RECORD)
    configuration = configure(budget.home)
    gate = PolicyGate(configuration)
    directory = new_run_dir(budget.home / "evals", "followups-2-" + mode)
    scores, protected = [], []
    async with Engine(
        configuration,
        gate=gate,
        cache=SQLiteCache(budget.ledger.path),
        fallback=BudgetedFallback(gate, budget),
    ) as engine:
        for index, case in enumerate(cases, 1):
            before = await budget.summary()
            if case.id in reused:
                result = ScrapeResult(reused[case.id])
            else:
                with request_scope("eval"):
                    result = await engine.scrape_with_artifact(case.url, options_for(case, mode))
            await asyncio.to_thread(_save_capture, case, result, directory)
            scores.append(
                await asyncio.to_thread(_write_output, directory / "outputs", case, result.document)
            )
            after = await budget.summary()
            if case.url in budget.allowed:
                protected.append(
                    {
                        "id": case.id,
                        "status": result.document.status,
                        "words": result.document.stats.words,
                        "tier": result.document.tier,
                        "warnings": result.document.diagnostics.warnings,
                        "credits": None if after["reserved"] else after["used"] - before["used"],
                        "provider_calls": after["calls"] - before["calls"],
                    }
                )
            log.info("%s %s/%s %s %s", mode, index, len(cases), case.id, result.document.status)
            (directory / "credits.json").write_text(
                json.dumps(after, indent=2) + "\n", encoding="utf-8"
            )
    await asyncio.to_thread(Run(label="followups-2-" + mode, results=tuple(scores)).save, directory)
    finish_run(
        directory, cases, offline=False, label="followups-2-" + mode, reused_blocked=tuple(reused)
    )
    (directory / "protected.json").write_text(
        json.dumps(protected, indent=2) + "\n", encoding="utf-8"
    )
    return directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("direct", "fallback"), required=True)
    parser.add_argument("--saved-captures", type=Path, required=True)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with run_lock():
        directory = asyncio.run(run(arguments.mode, arguments.saved_captures))
    sys.stdout.write(json.dumps({"directory": str(directory)}) + "\n")


if __name__ == "__main__":
    main()
