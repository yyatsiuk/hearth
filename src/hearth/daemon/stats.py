"""Usage statistics from rotated request logs; no page content is read."""

import asyncio
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.config import Settings, paths
from hearth.fallback.report import CreditStatus, credit_status
from hearth.models import Frozen

logger = logging.getLogger(__name__)


_KEPT_OPERATIONS = ("scrape", "batch", "search", "batch-search", "map", "crawl", "evidence")

type Outcome = Literal["read", "refused", "failed", "other"]

# By status alone, so no table of block kinds has to be kept. `refused` is the site answering
# "no" (a bot check, a sign-in or consent wall, a missing page); `failed` is hearth failing to
# get an answer. `consent_wall` is in `models.Status`, so it is classified here too, and a test
# fails when a status the code can produce is missing from this table.
STATUS_OUTCOMES: dict[str, Outcome] = {
    "ok": "read",
    "blocked": "refused",
    "login_wall": "refused",
    "consent_wall": "refused",
    "not_found": "refused",
    "error": "failed",
    "unsupported": "other",
    "cancelled": "other",
    "degraded": "other",
    "empty": "other",
}


def outcome(status: str) -> Outcome:
    return STATUS_OUTCOMES.get(status, "other")


class RequestEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    time: datetime
    operation: str
    host: str = ""
    tier: str | None = None
    status: str
    milliseconds: int = Field(default=0, ge=0)
    block_kind: str | None = None
    empty_search: bool = False
    cached: bool = False
    pages: int = 0
    pages_read: int = 0
    http_status: int | None = None
    ended: str | None = None

    @property
    def is_page_read(self) -> bool:
        return self.operation == "scrape" and self.tier is not None


class GroupStats(Frozen):
    requests: int
    success_rate: float
    median_ms: float
    read: int = 0
    refused: int = 0
    failed: int = 0
    other: int = 0
    page_reads: int = 0


class UsageStats(Frozen):
    requests: int
    by_tier: dict[str, GroupStats]
    by_host: dict[str, GroupStats]
    block_kinds: dict[str, int]
    empty_searches: int
    invalid_lines: int = 0
    firecrawl: CreditStatus | None = None
    days: int = 7
    page_reads: int = 0
    page_read: int = 0
    page_refused: int = 0
    page_failed: int = 0
    failed_kinds: dict[str, int] = Field(default_factory=dict)
    refused_kinds: dict[str, int] = Field(default_factory=dict)
    remembered_failures: int = 0
    ended_before_read: dict[str, int] = Field(default_factory=dict)
    batch_calls: int = 0
    batch_pages: int = 0
    batch_pages_read: int = 0
    batch_complete: int = 0
    searches: int = 0
    batch_searches: int = 0
    degraded_searches: int = 0
    evidence_calls: int = 0
    evidence_failed: int = 0
    # Pages of the Rust read by what became of them since the daemon started (engine/core.py);
    # empty while Python reads every page.
    page_core: dict[str, int] = Field(default_factory=dict)


def _group(values: list[RequestEvent]) -> GroupStats:
    counts = Counter(outcome(e.status) for e in values)
    return GroupStats(
        requests=len(values),
        success_rate=sum(e.status == "ok" for e in values) / len(values),
        median_ms=median(e.milliseconds for e in values),
        read=counts["read"],
        refused=counts["refused"],
        failed=counts["failed"],
        other=counts["other"],
        page_reads=sum(e.is_page_read for e in values),
    )


def _groups(events: Iterable[RequestEvent], *, by_host: bool) -> dict[str, GroupStats]:
    groups: dict[str, list[RequestEvent]] = defaultdict(list)
    for event in events:
        if by_host:
            # Search, batch and evidence rows carry no host; only a page read may have none.
            if event.host or event.is_page_read:
                groups[event.host or "(multiple/none)"].append(event)
        else:
            groups[event.tier or "service"].append(event)
    return {key: _group(values) for key, values in sorted(groups.items())}


def _read_events(path: Path, cutoff: datetime) -> tuple[tuple[RequestEvent, ...], int]:
    events: list[RequestEvent] = []
    invalid = 0
    files = sorted(path.parent.glob(path.name + ".[0-9]*"))
    if path.exists():
        files.append(path)
    for source in files:
        with source.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    raw = json.loads(line)
                    if not isinstance(raw, dict):
                        raise ValueError("Log row is not an object")
                    if raw.get("operation") not in _KEPT_OPERATIONS:
                        continue
                    event = RequestEvent.model_validate(raw)
                    if event.time.tzinfo is None:
                        raise ValueError("Log time has no timezone")
                    if event.time >= cutoff:
                        events.append(event)
                except (ValidationError, ValueError):
                    invalid += 1
    if invalid:
        logger.warning({"operation": "diagnostic", "event": "invalid_log_rows", "count": invalid})
    return tuple(events), invalid


def _counts(reasons: Iterable[str]) -> dict[str, int]:
    counts = Counter(reasons)
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _page_fields(events: tuple[RequestEvent, ...]) -> dict[str, object]:
    reads = [e for e in events if e.is_page_read]
    failed = [e for e in reads if outcome(e.status) == "failed"]
    refused = [e for e in reads if outcome(e.status) == "refused"]
    return {
        "page_reads": len(reads),
        "page_read": sum(outcome(e.status) == "read" for e in reads),
        "page_refused": len(refused),
        "page_failed": len(failed),
        "failed_kinds": _counts(e.block_kind or "none" for e in failed),
        "refused_kinds": _counts(e.block_kind or "none" for e in refused),
        "remembered_failures": sum(e.cached for e in failed),
        "ended_before_read": _counts(
            e.ended or (f"HTTP {e.http_status}" if e.http_status is not None else "unknown")
            for e in events
            if e.operation == "scrape" and e.tier is None and e.status != "ok"
        ),
    }


def _call_fields(events: tuple[RequestEvent, ...]) -> dict[str, object]:
    batches = [e for e in events if e.operation == "batch"]
    searches = [e for e in events if e.operation in ("search", "batch-search")]
    evidence = [e for e in events if e.operation == "evidence"]
    return {
        "batch_calls": len(batches),
        "batch_pages": sum(e.pages for e in batches),
        "batch_pages_read": sum(e.pages_read for e in batches),
        "batch_complete": sum(e.pages > 0 and e.pages_read == e.pages for e in batches),
        "searches": len(searches),
        "batch_searches": sum(e.operation == "batch-search" for e in searches),
        "degraded_searches": sum(e.status == "degraded" for e in searches),
        "evidence_calls": len(evidence),
        "evidence_failed": sum(outcome(e.status) == "failed" for e in evidence),
    }


def read_stats(
    path: Path | None = None, *, days: int = 7, now: datetime | None = None
) -> UsageStats:
    if days < 1:
        raise ValueError("days must be positive")
    events, invalid = _read_events(
        path or paths().log_file, (now or datetime.now(UTC)) - timedelta(days=days)
    )
    return UsageStats(
        requests=len(events),
        by_tier=_groups(events, by_host=False),
        by_host=_groups(events, by_host=True),
        block_kinds=dict(Counter(e.block_kind for e in events if e.block_kind)),
        empty_searches=sum(
            e.empty_search or (e.operation == "search" and e.status == "empty") for e in events
        ),
        invalid_lines=invalid,
        days=days,
        **_page_fields(events),
        **_call_fields(events),
    )


async def collect_stats(settings: Settings | None = None, *, days: int = 7) -> UsageStats:
    if settings is None:
        settings = await asyncio.to_thread(Settings)
    usage = await asyncio.to_thread(read_stats, days=days)
    credits = await credit_status(settings.fallback.firecrawl)
    return usage.model_copy(update={"firecrawl": credits})
