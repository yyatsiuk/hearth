"""The printed `hearth stats` report: hearth's own failures apart from the site's answers."""

from hearth.daemon.stats import GroupStats, UsageStats
from hearth.fallback.report import render_credits

DEFAULT_HOSTS = 15


def _pct(count: int, total: int) -> str:
    return f"{count / total:.1%}" if total else "0.0%"


def _counts(kinds: dict[str, int]) -> str:
    return ", ".join(f"{name} {count:,}" for name, count in kinds.items())


def _median(value: float) -> str:
    return f"{value:,.1f}".removesuffix(".0")


def _row(name: str, group: GroupStats) -> str:
    total = group.requests
    cells = [_pct(group.read, total)]
    for count in (group.refused, group.failed):
        cells.append("-" if not count and not group.page_reads else _pct(count, total))
    return f"{name} | {total:,} | " + " | ".join(cells) + f" | {_median(group.median_ms)}"


def _table(label: str, groups: dict[str, GroupStats]) -> list[str]:
    header = f"{label} | requests | read | refused | failed | median ms"
    return [header, *(_row(name, group) for name, group in groups.items())]


def _page_lines(stats: UsageStats) -> list[str]:
    total = stats.page_reads
    if not total:
        return []
    other = total - stats.page_read - stats.page_refused - stats.page_failed
    lines = [
        f"Page reads: {total:,} · read {_pct(stats.page_read, total)}"
        f" · refused by the site {_pct(stats.page_refused, total)}"
        f" · failed {_pct(stats.page_failed, total)} · other {_pct(other, total)}"
    ]
    if stats.failed_kinds:
        line = f"Failed: {_counts(stats.failed_kinds)}"
        if stats.remembered_failures:
            line += f" ({stats.remembered_failures:,} answered from a remembered failure)"
        lines.append(line)
    if stats.refused_kinds:
        lines.append(f"Refused: {_counts(stats.refused_kinds)}")
    return lines


def _core_lines(stats: UsageStats) -> list[str]:
    """What became of the pages given to the Rust read; nothing while Python reads them all."""
    if not stats.page_core:
        return []
    return [f"Rust page read since the daemon started: {_counts(stats.page_core)}"]


def _call_lines(stats: UsageStats) -> list[str]:
    lines: list[str] = []
    if reasons := stats.ended_before_read:
        lines.append(f"Ended before a read: {sum(reasons.values()):,} · {_counts(reasons)}")
    if stats.batch_calls:
        lines.append(
            f"Batch reads: {stats.batch_calls:,} calls · {stats.batch_pages_read:,} of "
            f"{stats.batch_pages:,} pages read ({_pct(stats.batch_pages_read, stats.batch_pages)})"
            f" · every page read in {stats.batch_complete:,} calls"
        )
    if stats.searches:
        lines.append(
            f"Search calls: {stats.searches:,} ({stats.batch_searches:,} batch)"
            f" · degraded {stats.degraded_searches:,} · empty {stats.empty_searches:,}"
        )
    if stats.evidence_calls:
        lines.append(f"Evidence: {stats.evidence_calls:,} calls · {stats.evidence_failed:,} failed")
    return lines


def _host_lines(stats: UsageStats, hosts: int) -> list[str]:
    total = len(stats.by_host)
    if hosts == 0:
        listed = dict(stats.by_host)
        title = f"Hosts: {total:,}, all listed"
    else:
        trouble = [(n, g) for n, g in stats.by_host.items() if g.failed or g.refused]
        trouble.sort(key=lambda item: (-item[1].failed, -item[1].refused, item[0]))
        listed = dict(trouble[:hosts])
        title = (
            f"Hosts with a failed or refused read: {len(trouble):,} of {total:,}"
            " (--hosts 0 lists every host)"
        )
    return [title, *_table("Host", listed)]


def render_stats(stats: UsageStats, *, hosts: int = DEFAULT_HOSTS) -> str:
    if hosts < 0:
        raise ValueError("hosts cannot be negative")
    days = f"{stats.days} day" + ("" if stats.days == 1 else "s")
    if stats.requests:
        lines = [
            f"Requests: {stats.requests:,} in {days}",
            *_page_lines(stats),
            *_call_lines(stats),
            *_table("Tier", stats.by_tier),
            *_host_lines(stats, hosts),
        ]
    else:
        lines = [f"No requests in the last {days}."]
    lines.extend(_core_lines(stats))
    if stats.invalid_lines:
        lines.append(f"Warnings: {stats.invalid_lines} malformed log lines skipped")
    if stats.firecrawl:
        lines.append(render_credits(stats.firecrawl))
    return "\n".join(lines)
