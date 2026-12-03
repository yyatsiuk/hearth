"""Usage statistics from rotated request logs; no page content is read."""

import asyncio
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.config import Settings, paths
from hearth.fallback.report import CreditStatus, credit_status, render_credits
from hearth.models import Frozen

logger = logging.getLogger(__name__)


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


class GroupStats(Frozen):
    requests: int
    success_rate: float
    median_ms: float


class UsageStats(Frozen):
    requests: int
    by_tier: dict[str, GroupStats]
    by_host: dict[str, GroupStats]
    block_kinds: dict[str, int]
    empty_searches: int
    invalid_lines: int = 0
    firecrawl: CreditStatus | None = None


def _groups(events: Iterable[RequestEvent], *, by_host: bool) -> dict[str, GroupStats]:
    groups: dict[str, list[RequestEvent]] = defaultdict(list)
    for event in events:
        key = event.host or "(multiple/none)" if by_host else event.tier or "service"
        groups[key].append(event)
    return {
        key: GroupStats(
            requests=len(values),
            success_rate=sum(e.status == "ok" for e in values) / len(values),
            median_ms=median(e.milliseconds for e in values),
        )
        for key, values in sorted(groups.items())
    }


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
                    if raw.get("operation") not in ("scrape", "batch", "search", "map", "crawl"):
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
    )


async def collect_stats(settings: Settings | None = None, *, days: int = 7) -> UsageStats:
    if settings is None:
        settings = await asyncio.to_thread(Settings)
    usage = await asyncio.to_thread(read_stats, days=days)
    credits = await credit_status(settings.fallback.firecrawl)
    return usage.model_copy(update={"firecrawl": credits})


def render_stats(stats: UsageStats) -> str:
    lines = [f"Requests: {stats.requests}; empty searches: {stats.empty_searches}"]
    for label, groups in (("Tier", stats.by_tier), ("Host", stats.by_host)):
        lines.append(f"{label} | requests | success | median ms")
        lines.extend(
            f"{name} | {group.requests} | {group.success_rate:.1%} | {group.median_ms:g}"
            for name, group in groups.items()
        )
    lines.append(
        "Block kinds: "
        + (", ".join(f"{name}={count}" for name, count in stats.block_kinds.items()) or "none")
    )
    if stats.invalid_lines:
        lines.append(f"Warnings: {stats.invalid_lines} malformed log lines skipped")
    if stats.firecrawl:
        lines.append(render_credits(stats.firecrawl))
    return "\n".join(lines)
