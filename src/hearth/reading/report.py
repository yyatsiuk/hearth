"""Report UTC coverage and group the observations a read journal actually contains."""

import errno
import json
import os
import re
import stat
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from hearth.system.directories import Directory, open_directory

Group = Literal["site", "day", "hour", "tool", "client"]
_SCOPE = (
    "Daemon page and search results (excludes discovery, provider/registry HTTP "
    "and in-process reads)"
)
_LEGACY_NOTE = "site only; batch and evidence reads not itemised (successful aggregate pages only)"
_DAILY = re.compile(r"reads-(\d{4}-\d{2}-\d{2})\.jsonl")
_AGENTS = {
    "codex": "Codex",
    "codex-cli": "Codex",
    "claude": "Claude Code",
    "claude code": "Claude Code",
    "cursor": "Cursor",
}
_UNKNOWN = "(unknown site)"


class _Process(BaseModel):
    pid: int
    name: str
    start: float = Field(allow_inf_nan=False)


def _started(seconds: float) -> str:
    # Process ID and start time identify one session; the raw epoch float is unreadable.
    when = datetime.fromtimestamp(seconds, UTC).isoformat(sep=" ", timespec="milliseconds")
    return when.removesuffix("+00:00") + "Z"


class _Entry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    start: AwareDatetime
    tool: str
    client: tuple[_Process, ...] = Field(default=(), max_length=4)
    host: str = ""
    final_host: str | None = None
    results: int | None = Field(default=None, ge=0)
    ms: float | int | None = None
    tier: str | None = None
    status: str | None = None
    block: str | None = None
    cached: bool | None = None
    words: int | None = None
    egress: str | None = None
    surface: Literal["cli", "mcp"] | None = None

    def client_label(self) -> str:
        if not self.client:
            return "(unknown client)"
        for process in self.client:
            if agent := _AGENTS.get(process.name.casefold()):
                return f"{agent} (PID {process.pid}, started {_started(process.start)})"
        parent = self.client[1] if len(self.client) > 1 else self.client[0]
        names = " ← ".join(p.name for p in self.client)
        return f"{names} (PID {parent.pid}, started {_started(parent.start)})"


@dataclass(frozen=True)
class _Observation:
    entry: _Entry
    reads: int = 0
    searches: int = 0
    legacy: bool = False
    unitemised: int = 0
    unconfirmed: int = 0
    legacy_requests: int = 0  # Start site or operation known, page count unavailable.

    def group(self, by: Group) -> str:
        entry = self.entry
        if by == "day":
            return entry.start.astimezone(UTC).date().isoformat()
        if by == "hour":
            return entry.start.astimezone(UTC).strftime("%Y-%m-%dT%H:00Z")
        if by == "client":
            return entry.client_label()
        if by == "tool":
            return entry.tool
        return entry.host or ("(search)" if self.searches else _UNKNOWN)


def _host(value: object) -> str:
    # Legacy rows should contain a bare host. Never echo an arbitrary string in this field.
    if isinstance(value, str) and all(c.isalnum() or c in ".:_-" for c in value):
        return value.lower()
    return ""


def _legacy(row: dict[str, Any]) -> _Observation | None:
    # log_request always sets duration and status. Search diagnostics reuse its operation name.
    if "event" in row or not isinstance(row.get("status"), str) or "milliseconds" not in row:
        return None
    op = row.get("operation")
    if op not in (
        "scrape",
        "batch",
        "evidence",
        "evidence-read",
        "map",
        "crawl",
        "library-sync",
        "search",
        "batch-search",
    ):
        return None
    # Aggregate page counters have no individual sites, even if a request has a host.
    host = _host(row.get("host")) if op in ("scrape", "map", "crawl", "library-sync") else ""
    entry = _Entry.model_validate({"start": row.get("time"), "tool": op, "host": host})
    if op == "scrape" and host:
        return _Observation(entry, reads=1, legacy=True)
    pages = row.get("pages")
    if op in ("batch", "evidence", "evidence-read") and type(pages) is int and pages >= 0:
        # Batch deadlines and unread evidence candidates can both produce error Documents.
        # Only pages_read (successful Documents) proves how many were actually read.
        confirmed = row.get("pages_read", 0)
        if type(confirmed) is not int or not 0 <= confirmed <= pages:
            raise ValueError("Invalid aggregate count")
        return _Observation(
            entry, reads=confirmed, unitemised=confirmed, unconfirmed=pages - confirmed, legacy=True
        )
    if op == "search":
        return _Observation(entry, searches=1, legacy=True)
    return _Observation(entry, legacy_requests=1, legacy=True)


@dataclass
class _Report:
    groups: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    totals: Counter[str] = field(default_factory=Counter)
    first_daily: date | None = None
    first: datetime | None = None
    last: datetime | None = None
    invalid: int = 0
    skipped_files: int = 0
    legacy: bool = False
    raw: list[tuple[datetime, str]] = field(default_factory=list)

    def add(self, item: _Observation, by: Group, raw: bool, recorded_time: object) -> None:
        entry = item.entry
        when = entry.start.astimezone(UTC)
        self.first = min(self.first, when) if self.first else when
        self.last = max(self.last, when) if self.last else when
        self.legacy |= item.legacy
        group = self.groups[item.group(by)]
        group.update(reads=item.reads, searches=item.searches, legacy_requests=item.legacy_requests)
        self.totals.update(
            reads=item.reads,
            searches=item.searches,
            without_site=0 if entry.host else item.reads,
            without_client=0 if entry.client else item.reads,
            unitemised_reads=item.unitemised,
            unconfirmed_pages=item.unconfirmed,
            legacy_requests=item.legacy_requests,
        )
        if (
            raw
            and not item.unitemised
            and not item.legacy_requests
            and (item.reads or item.searches)
        ):
            data = entry.model_dump(mode="json", exclude_unset=True)
            if item.legacy:
                data["legacy"] = True
                data["time"] = data.pop("start")  # Legacy records give the request end time.
            elif isinstance(recorded_time, str):
                data["start"] = recorded_time
            self.raw.append((when, json.dumps(data, ensure_ascii=False)))

    def coverage(self) -> dict[str, object]:
        summary: dict[str, object] = {
            "scope": _SCOPE,
            "first": _utc(self.first),
            "last": _utc(self.last),
            **{
                k: self.totals[k]
                for k in (
                    "reads",
                    "without_client",
                    "without_site",
                    "searches",
                    "unitemised_reads",
                    "legacy_requests",
                )
            },
        }
        if self.legacy:
            summary["legacy"] = _LEGACY_NOTE
            summary["unconfirmed_pages"] = self.totals["unconfirmed_pages"]
            if self.first_daily:
                summary["legacy_before"] = self.first_daily.isoformat()
        if self.invalid:
            summary["invalid_rows"] = self.invalid
        if self.skipped_files:
            summary["skipped_files"] = self.skipped_files
        return summary


def _utc(when: datetime | None) -> str | None:
    return when.isoformat().replace("+00:00", "Z") if when else None


@contextmanager
def _directory(
    opened: Callable[[], AbstractContextManager[Directory]],
) -> Iterator[Directory | None]:
    with ExitStack() as stack:
        try:
            directory: Directory | None = stack.enter_context(opened())
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                raise
            directory = None
        yield directory


def _lines(directory: Directory, name: str, report: _Report) -> Iterator[bytes]:
    try:
        fd = directory.open(name, os.O_RDONLY, wait=False)
    except OSError as exc:
        # Windows refuses to open a folder with EACCES where other systems open it, so
        # a file replaced by a folder after the listing is told apart from one we may not read.
        replaced = exc.errno == errno.EACCES and name not in directory.files()
        if exc.errno not in (errno.ENOENT, errno.ELOOP, errno.ENXIO) and not replaced:
            raise
        report.skipped_files += 1
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            report.skipped_files += 1
            return
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield from stream
    finally:
        os.close(fd)


@dataclass(frozen=True)
class _Window:
    since: date
    until: date
    site: str | None


def _load(
    report: _Report,
    lines: Iterator[bytes],
    window: _Window,
    by: Group,
    raw: bool,
    *,
    legacy: bool = False,
    first_daily: date | None = None,
) -> None:
    for line in lines:
        try:
            data = json.loads(line)
            if not isinstance(data, dict):
                raise ValueError("Expected a row")
            if legacy:
                item = _legacy(data)
                if item is None:
                    continue
            else:
                entry = _Entry.model_validate(data)
                search = entry.results is not None
                item = _Observation(entry, reads=int(not search), searches=int(search))
            day = item.entry.start.astimezone(UTC).date()
        except (ValueError, OverflowError):
            report.invalid += 1
            continue
        if legacy and first_daily is not None and day >= first_daily:
            continue
        if window.since <= day <= window.until and (
            window.site is None or window.site == item.entry.host.lower()
        ):
            report.add(item, by, raw, data.get("start"))


def _read(logs: Path, window: _Window, by: Group, raw: bool) -> _Report:
    report = _Report()
    with _directory(lambda: open_directory(logs)) as directory:
        if directory is None:
            return report
        with _directory(lambda: closing(directory.enter("reads"))) as daily:
            if daily is not None:
                for name in sorted(daily.files()):
                    if match := _DAILY.fullmatch(name):
                        try:
                            day = date.fromisoformat(match[1])
                        except ValueError:
                            continue
                        if report.first_daily is None:
                            report.first_daily = day
                        if window.since <= day <= window.until:
                            _load(report, _lines(daily, name, report), window, by, raw)
        if report.first_daily is None or window.since < report.first_daily:
            for name in sorted(directory.files()):
                if re.fullmatch(r"hearthd\.jsonl(?:\.\d+)?", name):
                    _load(
                        report,
                        _lines(directory, name, report),
                        window,
                        by,
                        raw,
                        legacy=True,
                        first_daily=report.first_daily,
                    )
    return report


def _date(value: str | None, default: date) -> date:
    if value is None:
        return default
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a UTC date in YYYY-MM-DD format.") from None


def report_lines(
    logs: Path,
    *,
    by: Group,
    site: str | None,
    since: str | None,
    until: str | None,
    json_output: bool,
    raw: bool,
) -> Iterator[str]:
    window = _Window(_date(since, date.min), _date(until, date.max), site.lower() if site else None)
    if window.since > window.until:
        raise ValueError("--since must be on or before --until.")
    report = _read(logs, window, by, raw)
    summary = report.coverage()
    if json_output or raw:
        yield json.dumps({"coverage": summary})
    else:
        span = f"{summary['first']} to {summary['last']}" if report.first else "no matching records"
        line = (
            f"Coverage (UTC) {span} | {summary['reads']} reads | "
            f"{summary['without_client']} without client | "
            f"{summary['without_site']} without site | {summary['searches']} searches | {_SCOPE}"
        )
        if report.legacy:
            source = f"before {report.first_daily}" if report.first_daily else "request log"
            line += (
                f" | {source}: {_LEGACY_NOTE} | {summary['unitemised_reads']} unitemised reads"
                f" | {summary['unconfirmed_pages']} other page results unconfirmed"
                f" | {summary['legacy_requests']} requests with unknown page count"
            )
        if report.invalid:
            line += f" | {report.invalid} invalid rows skipped"
        if report.skipped_files:
            line += f" | {report.skipped_files} changed files skipped"
        yield line
    if raw:
        yield from (line for _, line in sorted(report.raw, key=lambda pair: pair[0]))
        return
    keys = ["reads", "searches"]
    if report.totals["legacy_requests"]:
        keys.append("legacy_requests")
    if not json_output:
        yield " | ".join([by, *keys])
    for group, counts in sorted(report.groups.items()):
        if json_output:
            yield json.dumps({by: group, **{key: counts[key] for key in keys}}, ensure_ascii=False)
        else:
            yield " | ".join([group, *(str(counts[key]) for key in keys)])
