"""The `changes` reply to "what is the latest release": short, notes only when asked for.

docs/DESIGN.md section 8, Package changes. Without `since`, the reply was every release of the last
twelve months with its notes, 1,500 to 3,000 characters for "what is the current version"
(developer run, 2026-11-26). Now a call without `since` gets the current version and its
date, the previous release and its date, and one line naming the call that gives the notes.
A runtime (`changes go`) gets its release record (records_runtime.py) the same way.
"""

from __future__ import annotations

from datetime import UTC, datetime

from hearth.changes.models import ECOSYSTEM_NAMES, ChangesReport
from hearth.changes.render import render_changes
from hearth.document_output import _line
from hearth.runtime_reading import RuntimeReport

# Where each project writes its release notes: the `changes` call for one that publishes
# GitHub releases, its own notes page otherwise.
NOTES = {
    "python": "https://docs.python.org/3/whatsnew/changelog.html",
    "node": "changes github:nodejs/node --since YYYY-MM-DD",
    "go": "https://go.dev/doc/devel/release",
    "rust": "https://doc.rust-lang.org/stable/releases.html",
    "postgresql": "https://www.postgresql.org/docs/release/",
    "kubernetes": "changes github:kubernetes/kubernetes --since YYYY-MM-DD",
    "php": "https://www.php.net/ChangeLog-8.php",
    "ruby": "https://www.ruby-lang.org/en/downloads/releases/",
}


def render_latest(report: ChangesReport) -> str:
    """Current and previous release with their dates, and how to get the notes."""
    if report.error or not report.current:
        return render_changes(report)
    target = report.target
    name = f"{_line(target.name)} ({ECOSYSTEM_NAMES[target.ecosystem]})"
    released = f", released {_day(report.current_published)}" if report.current_published else ""
    previous = next(
        (r for r in report.releases if r.version != report.current and not r.prerelease), None
    )
    before = (
        f"Previous release: {_line(previous.version)[:80]}, released {_day(previous.published)}"
        if previous
        else f"Previous release: none since {report.since}"
    )
    since = _day(previous.published) if previous else "YYYY-MM-DD"
    read = report.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    source = _line(report.sources[0]) if report.sources else "none"
    return "\n".join(
        [
            f"Changes: {name} · current {_line(report.current)[:80]}{released}",
            before,
            f"Source: {source} · read {read}" + (" (cached)" if report.cached else ""),
            f"Release notes: call changes again with since={since} for each release since "
            "then with its notes.",
        ]
    )


def render_runtime(report: RuntimeReport) -> str:
    """`changes go`: the release record, and where the project writes its notes."""
    return f"{report.text()}\n\nRelease notes: {NOTES[report.name]}"


def _day(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d") if value else ""
