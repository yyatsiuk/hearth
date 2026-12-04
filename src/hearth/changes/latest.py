"""The `changes` reply to "what is the latest release": short, notes only when asked for.

docs/DESIGN.md section 8, Package changes. Without `since`, the reply was every release of the last
twelve months with its notes, 1,500 to 3,000 characters for "what is the current version"
(developer run, 2026-11-26). Now a call without `since` gets the current version and its
date, the previous release and its date, and one line naming the call that gives the notes.
A runtime (`changes go`) gets its release record (records_runtime.py) the same way.
"""

from __future__ import annotations

import json
import shlex
from datetime import UTC, datetime

from hearth.changes.models import ECOSYSTEM_NAMES, ChangesReport, Release
from hearth.changes.render import Surface, render_changes
from hearth.changes.runtime_reading import RuntimeReport
from hearth.changes.target import DEFAULT_MAX_CHARS
from hearth.changes.versions import ordered_version
from hearth.output.reply_text import _line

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
_RUNTIME_REPOS = {
    "node": "github:nodejs/node",
    "kubernetes": "github:kubernetes/kubernetes",
}


def render_latest(
    report: ChangesReport,
    *,
    max_chars: int | None = None,
    source: Surface = "mcp",
) -> str:
    """Current and previous release with their dates, and how to get the notes."""
    if report.error or not report.current:
        return render_changes(report, max_chars or DEFAULT_MAX_CHARS, source=source)
    target = report.target
    name = f"{_line(target.name)} ({ECOSYSTEM_NAMES[target.ecosystem]})"
    released = f", released {_day(report.current_published)}" if report.current_published else ""
    previous, same_day = _previous(report)
    before = (
        f"Previous release: {_line(previous.version)[:80]}, released {_day(previous.published)}"
        if previous
        else f"Previous release: none since {report.since}"
    )
    if (
        previous is None
        and (key := ordered_version(report.current))
        and any(not r.prerelease and r.version != report.current for r in report.releases)
    ):
        line = f"{key[1].major}.{key[1].minor}"
        before = f"Previous release: none on the {line} line since {report.since}"
    since = _day(previous.published) if previous else "YYYY-MM-DD"
    read = report.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    source_url = _line(report.sources[0]) if report.sources else "none"
    read_notes = (
        f"hearth changes {shlex.quote(target.label)} --since {since}"
        if source == "cli"
        else f"call changes again with since={since}"
    )
    lines = [
        f"Changes: {name} · current {_line(report.current)[:80]}{released}",
        before,
        *([f"Also released on {_day(report.current_published)}: {same_day}"] if same_day else []),
        f"Source: {source_url} · read {read}" + (" (cached)" if report.cached else ""),
        f"Release notes: {read_notes} for each release since then with its notes.",
    ]
    if max_chars is not None:
        lines.append(_latest_max_chars_note(target.label, since, max_chars, source))
    return "\n".join(lines)


def _previous(report: ChangesReport) -> tuple[Release | None, str]:
    current = ordered_version(report.current or "")
    if current is None:
        # Opaque GitHub release names have no numeric line; keep the repository's listing.
        return next(
            (r for r in report.releases if r.version != report.current and not r.prerelease), None
        ), ""
    prefix, version = current
    same_line_lower = []
    earlier_lines = []
    concurrent = []
    for release in report.releases:
        key = ordered_version(release.version)
        if release.prerelease or key is None or key[0] != prefix:
            continue
        candidate = key[1]
        same_line = (candidate.epoch, candidate.major, candidate.minor) == (
            version.epoch,
            version.major,
            version.minor,
        )
        if not same_line and _day(release.published) == _day(report.current_published):
            concurrent.append(_line(release.version)[:80])
        if candidate >= version:
            continue
        if same_line:
            same_line_lower.append((candidate, release))
        elif (
            report.current_published and release.published.date() < report.current_published.date()
        ):
            earlier_lines.append((candidate, release))
    # A line debut can follow another line. A concurrent backport is reported separately.
    # A literal publication date (e.g. certifi 2026.11.20) does not start a branch each month.
    dated = (
        report.current_published and version.release == report.current_published.utctimetuple()[:3]
    )
    debut = not any(version.release[2:]) and not version.is_postrelease
    lower = same_line_lower or (earlier_lines if (debut or dated) and not concurrent else [])
    previous = max(lower, key=lambda pair: pair[0])[1] if lower else None
    also = ", ".join(concurrent[:5])
    if len(concurrent) > 5:
        also += f" and {len(concurrent) - 5} more"
    return previous, also


def render_runtime(
    report: RuntimeReport,
    *,
    since: str | None = None,
    max_chars: int | None = None,
    source: Surface = "mcp",
) -> str:
    """`changes go`: the release record, and where the project writes its notes."""
    notes = NOTES[report.name]
    if repo := _RUNTIME_REPOS.get(report.name):
        notes = (
            f"hearth changes {repo} --since YYYY-MM-DD"
            if source == "cli"
            else f"target={repo}, since=YYYY-MM-DD"
        )
    base = f"{report.text()}\n\nRelease notes: {notes}"
    if note := _runtime_option_note(report.name, since, max_chars, source):
        return f"{base}\n\n{note}"
    return base


def _latest_max_chars_note(target: str, since: str, max_chars: int, source: Surface) -> str:
    """Notice when `max_chars` was passed without `since` (D5 audit of ignored options)."""
    if source == "cli":
        cmd = shlex.join(
            ["hearth", "changes", target, "--since", since, "--max-chars", str(max_chars)]
        )
        return (
            f"Note: --max-chars {max_chars} was not applied "
            f"(without --since, only the current and previous releases are shown). Instead: {cmd}"
        )
    args = json.dumps(
        {"target": target, "since": since, "max_chars": max_chars}, ensure_ascii=False
    )
    return (
        f"Note: max_chars={max_chars} was not applied "
        f"(without since, only the current and previous releases are shown). "
        f"Instead: changes {args}"
    )


def _runtime_option_note(
    name: str, since: str | None, max_chars: int | None, source: Surface
) -> str | None:
    """One-line notice when `--since` or `--max-chars` cannot be applied to a runtime (D5)."""
    if since is None and max_chars is None:
        return None
    opts: list[str] = []
    if since is not None:
        opts.append(f"--since {since}" if source == "cli" else f"since={since}")
    if max_chars is not None:
        opts.append(f"--max-chars {max_chars}" if source == "cli" else f"max_chars={max_chars}")
    joined = " and ".join(opts)
    verb = "were not applied" if len(opts) > 1 else "was not applied"
    if since is None:
        return f"Note: {joined} {verb} (release records are short summaries of current lines)."
    instead = _runtime_instead(name, since, max_chars, source)
    return f"Note: {joined} {verb} (release records list current lines only). Instead: {instead}"


def _runtime_instead(name: str, since: str, max_chars: int | None, source: Surface) -> str:
    if repo := _RUNTIME_REPOS.get(name):
        if source == "cli":
            argv = ["hearth", "changes", repo, "--since", since]
            if max_chars is not None:
                argv.extend(["--max-chars", str(max_chars)])
            return shlex.join(argv)
        payload: dict[str, object] = {"target": repo, "since": since}
        if max_chars is not None:
            payload["max_chars"] = max_chars
        return "changes " + json.dumps(payload, ensure_ascii=False)
    url = NOTES[name]
    query = f"changes since {since}"
    if source == "cli":
        return shlex.join(["hearth", "scrape", "--query", query, url])
    return "scrape " + json.dumps({"url": url, "query": query}, ensure_ascii=False)


def _day(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d") if value else ""
