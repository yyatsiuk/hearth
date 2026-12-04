"""The `changes` reply: header, release notes within max_chars, and what was not available."""

from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

from hearth.changes.allocate import Item, Plan, allocate, render_body
from hearth.changes.models import ECOSYSTEM_NAMES, ChangesReport, Release
from hearth.changes.notes import blocks, rendered_chars, split_downloads
from hearth.changes.target import DEFAULT_MAX_CHARS, MAX_MAX_CHARS, check_max_chars
from hearth.changes.versions import drop_superseded, release_kind
from hearth.output.reply_text import _delimiters, _line

type Surface = Literal["cli", "mcp"]
_LABEL = "release notes"


def render_changes(
    report: ChangesReport,
    max_chars: int = DEFAULT_MAX_CHARS,
    *,
    source: Surface = "mcp",
) -> str:
    check_max_chars(max_chars)
    if report.error:
        lines = [*_header(report, 0), f"Error: {_line(report.error)[:500]}"]
        return "\n".join(lines)[:max_chars]
    report = _without_superseded_prereleases(report)
    items = [_item(release) for release in report.releases]
    tail = _tail(report, items, source)
    if not items:
        lines = [*_header(report, 0), f"No releases since {report.since}.", *tail]
        return "\n".join(lines)[:max_chars]
    opening, closing = _delimiters(_LABEL)
    # When every block fits, leave the budget available for notes instead of a cut line.
    full = Plan(
        kept={i: frozenset(range(len(item.blocks))) for i, item in enumerate(items) if item.blocks}
    )
    full_text = _assemble(report, items, full, (opening, closing), tail, max_chars, source)
    if len(full_text) <= max_chars:
        return full_text
    # Reserve the longest possible header count and cut line before allocating notes.
    with_notes = sum(1 for item in items if item.blocks)
    reserve = (
        len(_cut_line(report, items, max_chars, len(items), len(items), source, budget=True)) + 1
    )
    longest = _header(report, max(0, with_notes - 1))
    fixed = len("\n".join([*longest, opening, closing, *tail])) + 1
    budget = max_chars - fixed - reserve
    for _ in range(3):
        plan = allocate(items, budget)
        text = _assemble(report, items, plan, (opening, closing), tail, max_chars, source)
        if len(text) <= max_chars:
            return text
        # The allocator counts every character; this only absorbs a miscount.
        budget -= len(text) - max_chars
    raise AssertionError(f"changes reply of {len(text)} exceeds max_chars={max_chars}")


def _without_superseded_prereleases(report: ChangesReport) -> ChangesReport:
    """Drop pre-releases whose final release is in the same range (D4)."""
    kept, dropped = drop_superseded(report.releases, lambda r: r.version, lambda r: r.prerelease)
    if not dropped:
        return report
    return report.model_copy(
        update={
            "releases": tuple(kept),
            "skipped_prereleases": report.skipped_prereleases + dropped,
        }
    )


def _assemble(
    report: ChangesReport,
    items: list[Item],
    plan: Plan,
    delimiters: tuple[str, str],
    tail: Sequence[str],
    max_chars: int,
    source: Surface,
) -> str:
    shown = len(plan.kept)
    lines = [*_header(report, shown), delimiters[0], render_body(items, plan), delimiters[1]]
    left_out, shortened = _cuts(items, plan)
    if left_out or shortened:
        lines.append(_cut_line(report, items, max_chars, left_out, shortened, source))
    return "\n".join([*lines, *tail])


def _date(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d")


def _version(value: str) -> str:
    return _line(value)[:80]


def _url(value: str | None) -> str | None:
    """A URL from metadata, shown only when it is a plain http(s) address."""
    text = (value or "").strip()
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:  # a malformed address, such as an unclosed IPv6 bracket
        return None
    if parts.scheme not in {"http", "https"} or not host or any(c.isspace() for c in text):
        return None
    return text[:200]


def _item(release: Release) -> Item:
    marks = (" · pre-release" if release.prerelease else "") + (
        " · deprecated" if release.deprecated else ""
    )
    version, day = _version(release.version), _date(release.published)
    url = _url(release.url)
    changes, downloads = split_downloads(blocks(release.notes) if release.notes else ())
    parsed = changes + downloads
    title = f"## {version} · {day}{marks}"
    if release.changelog_url:
        title += f"\nFrom changelog: {release.changelog_url}"
    return Item(
        title=title,
        notes_error=_line(release.notes_error)[:300] if release.notes_error else None,
        changelog_url=release.changelog_url,
        version=version,
        entry=f"{version} ({day})",
        url=url,
        blocks=parsed,
        download_start=len(changes),
        kind=release_kind(release.version, release.prerelease),
        full_chars=rendered_chars(parsed, range(len(parsed))) if parsed else 0,
    )


def _header(report: ChangesReport, shown: int) -> list[str]:
    target = report.target
    name = f"{_line(target.name)} ({ECOSYSTEM_NAMES[target.ecosystem]})"
    if report.error:
        sources = " · ".join(_line(s) for s in report.sources) or "none"
        return [f"Changes: {name}", f"Sources tried: {sources}"]
    if report.current and report.current_published:
        current = f"current {_version(report.current)}, released {_date(report.current_published)}"
    else:
        current = "current version unknown"
    count = len(report.releases)
    with_notes = sum(1 for r in report.releases if r.notes)
    total = (
        f"at least {count}"
        if report.target.ecosystem == "github"
        and (report.github_read_back_to or report.notes_status == "unavailable")
        else f"{count}"
    )
    fetched = report.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"Changes: {name} · {current}",
        f"Releases since {report.since}: {total}"
        + (
            " (pre-releases included: the current version is one)"
            if report.prereleases_included
            else ""
        )
        + f" · with GitHub release notes: {with_notes}"
        + (f" · notes shown here: {shown}" if shown < with_notes else ""),
        f"Sources: {_sources(report)} · read {fetched}" + (" (cached)" if report.cached else ""),
    ]
    if end := report.support_end:
        lines.append(f"Support for {end.minor} ends {end.date} · {end.source}")
    return lines


def _sources(report: ChangesReport) -> str:
    github = [s for s in report.sources if s.startswith("https://api.github.com/")]
    pages = [s for s in github if "/releases/tags/" not in s]
    others = [s for s in report.sources if s not in github]
    shown = [_line(s) for s in others]
    if pages:
        tags = len(github) - len(pages)
        counts = f"{len(pages)} pages" + (f", {tags} by tag" if tags else "")
        shown.append(_line(pages[0]) + (f" ({counts})" if len(pages) > 1 or tags else ""))
    return " · ".join(shown) or "none"


def _cuts(items: list[Item], plan: Plan) -> tuple[int, int]:
    left_out = sum(1 for i, item in enumerate(items) if item.blocks and i not in plan.kept)
    return left_out, len(plan.cut(items))


def _release_tag_template(report: ChangesReport, items: Sequence[Item]) -> str | None:
    """URL pattern for fetching one release's notes directly when left out of the summary."""
    for item in items:
        if not item.url or "/releases/tag/" not in item.url:
            continue
        base, _, tag = item.url.partition("/releases/tag/")
        if tag == item.version:
            return f"{base}/releases/tag/<version>"
        if tag == f"v{item.version}":
            return f"{base}/releases/tag/v<version>"
        return f"{base}/releases/tag/<tag>"
    repo = _url(report.repository)
    if repo and repo.startswith("https://github.com/"):
        return f"{repo.rstrip('/')}/releases/tag/<tag>"
    return None


def _cut_line(
    report: ChangesReport,
    items: Sequence[Item],
    max_chars: int,
    left_out: int,
    shortened: int,
    source: Surface,
    *,
    budget: bool = False,
) -> str:
    if source == "cli":
        size_opt, since_opt = "--max-chars", "--since"
    else:
        size_opt, since_opt = "max_chars", "since"
    more = (
        f"pass a larger {size_opt} (up to {MAX_MAX_CHARS:,}) or a later {since_opt}"
        if max_chars < MAX_MAX_CHARS
        else f"pass a later {since_opt}"
    )
    one = ""
    if left_out and (template := _release_tag_template(report, items)):
        one = (
            f", or read one release: hearth scrape {template}"
            if source == "cli"
            else f", or call scrape on {template}"
        )
    cli = source == "cli" and not budget
    bound = f"--max-chars {max_chars}" if cli else f"max_chars={max_chars:,}"
    marked = "as marked" if cli else "as marked above"
    return (
        f"Cut to fit {bound}: notes of {left_out} releases left out and "
        f"{shortened} shortened, {marked}; {more}{one}."
    )


def _tail(report: ChangesReport, items: list[Item], source: Surface) -> list[str]:
    lines = [_not_available(report, items)]
    if next_step := _changelog_next_step(report, items, source):
        lines.append(next_step)
    return lines


def _changelog_next_step(report: ChangesReport, items: list[Item], source: Surface) -> str | None:
    """Runnable command to read the package's changelog when no GitHub release notes exist (D5)."""
    changelog = _url(report.changelog)
    if not changelog or report.target.ecosystem == "github" or not items:
        return None
    if any(item.blocks for item in items):
        return None
    query = f"changes since {report.since}"
    if source == "cli":
        command = shlex.join(["hearth", "scrape", "--query", query, changelog])
    else:
        command = "scrape " + json.dumps({"url": changelog, "query": query}, ensure_ascii=False)
    return f"Next step: {command}"


def _not_available(report: ChangesReport, items: list[Item]) -> str:
    facts = []
    if report.skipped_prereleases:
        facts.append(
            f"{report.skipped_prereleases} pre-releases left out"
            + (" as separate entries" if report.inherited_notes else "")
        )
    if report.skipped_yanked:
        facts.append(f"{report.skipped_yanked} yanked versions left out")
    facts.extend(_notes_facts(report, items))
    return "Not available: " + ("; ".join(facts) if facts else "nothing") + "."


def _notes_facts(report: ChangesReport, items: list[Item]) -> list[str]:
    repo = _url(report.repository) or "the repository"
    changelog = _url(report.changelog)
    status = report.notes_status
    reason = _line(report.notes_detail or "GitHub did not answer")
    facts = {
        "no_releases": f"{repo} publishes no GitHub releases",
        "no_repository": "the registry names no source repository",
        "not_github": f"{repo} is not on GitHub, so its release notes were not read",
        "unavailable": f"release notes could not be read: {reason}",
    }
    found = [facts[status]] if status in facts else []
    if status == "ok" and report.notes_detail:
        found.append(_line(report.notes_detail))
    if status == "ok" and (
        missing := sum(1 for item in items if not item.blocks and not item.notes_error)
    ):
        found.append(f"{missing} of the {len(items)} releases have no GitHub release notes")
    if report.github_read_back_to:
        back_to = _date(report.github_read_back_to)
        found.append(
            f"GitHub releases were read back to {back_to} only (3 pages of 100)"
            + (
                "; older releases since then are missing"
                if report.target.ecosystem == "github"
                else "; older versions may have notes there"
            )
        )
    if found and changelog and report.target.ecosystem != "github":
        found.append(f"changelog: {changelog}")
    return found
