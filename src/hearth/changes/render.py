"""The `changes` reply: header, release notes within max_chars, and what was not available."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

from hearth.changes.allocate import Item, Plan, allocate, render_body
from hearth.changes.models import ECOSYSTEM_NAMES, ChangesReport, Release
from hearth.changes.notes import blocks
from hearth.changes.target import DEFAULT_MAX_CHARS, MAX_MAX_CHARS, check_max_chars
from hearth.changes.versions import is_patch
from hearth.document_output import _delimiters, _line

_LABEL = "release notes"


def render_changes(report: ChangesReport, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    check_max_chars(max_chars)
    if report.error:
        lines = [*_header(report, 0), f"Error: {_line(report.error)[:500]}"]
        return "\n".join(lines)[:max_chars]
    items = [_item(release) for release in report.releases]
    tail = _not_available(report, items)
    if not items:
        lines = [*_header(report, 0), f"No releases since {report.since}.", tail]
        return "\n".join(lines)[:max_chars]
    opening, closing = _delimiters(_LABEL)
    # The header's count and the cut line are reserved at their longest before the notes:
    # "notes shown here: N" appears only when N is below the releases with notes.
    with_notes = sum(1 for item in items if item.blocks)
    reserve = len(_cut_line(max_chars, len(items), len(items))) + 1
    longest = _header(report, max(0, with_notes - 1))
    fixed = len("\n".join([*longest, opening, closing, tail])) + 1
    budget = max_chars - fixed - reserve
    for _ in range(3):
        plan = allocate(items, budget)
        text = _assemble(report, items, plan, (opening, closing), tail, max_chars)
        if len(text) <= max_chars:
            return text
        # The allocator counts every character; this only absorbs a miscount.
        budget -= len(text) - max_chars
    raise AssertionError(f"changes reply of {len(text)} exceeds max_chars={max_chars}")


def _assemble(
    report: ChangesReport,
    items: list[Item],
    plan: Plan,
    delimiters: tuple[str, str],
    tail: str,
    max_chars: int,
) -> str:
    shown = len(plan.kept)
    lines = [*_header(report, shown), delimiters[0], render_body(items, plan), delimiters[1]]
    left_out, shortened = _cuts(items, plan)
    if left_out or shortened:
        lines.append(_cut_line(max_chars, left_out, shortened))
    return "\n".join([*lines, tail])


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
    return Item(
        title=f"## {version} · {day}{marks}",
        entry=f"{version} ({day})",
        marker=f"[notes cut; all of them: {url}]" if url else "[notes cut]",
        blocks=blocks(release.notes) if release.notes else (),
        patch=is_patch(release.version),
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
        if report.target.ecosystem == "github" and report.github_read_back_to
        else f"{count}"
    )
    fetched = report.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return [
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


def _sources(report: ChangesReport) -> str:
    pages = [s for s in report.sources if s.startswith("https://api.github.com/")]
    others = [s for s in report.sources if s not in pages]
    shown = [_line(s) for s in others]
    if pages:
        shown.append(_line(pages[0]) + (f" ({len(pages)} pages)" if len(pages) > 1 else ""))
    return " · ".join(shown) or "none"


def _cuts(items: list[Item], plan: Plan) -> tuple[int, int]:
    left_out = sum(1 for i, item in enumerate(items) if item.blocks and i not in plan.kept)
    return left_out, len(plan.cut(items))


def _cut_line(max_chars: int, left_out: int, shortened: int) -> str:
    more = (
        f"pass a larger max_chars (up to {MAX_MAX_CHARS:,}) or a later since"
        if max_chars < MAX_MAX_CHARS
        else "pass a later since"
    )
    return (
        f"Cut to fit max_chars={max_chars:,}: notes of {left_out} releases left out and "
        f"{shortened} shortened, as marked above; {more}."
    )


def _not_available(report: ChangesReport, items: list[Item]) -> str:
    facts = []
    if report.skipped_prereleases:
        facts.append(f"{report.skipped_prereleases} pre-releases left out")
    if report.skipped_yanked:
        facts.append(f"{report.skipped_yanked} yanked versions left out")
    facts.extend(_notes_facts(report, items))
    return "Not available: " + ("; ".join(facts) if facts else "nothing") + "."


def _notes_facts(report: ChangesReport, items: list[Item]) -> list[str]:
    repo = _url(report.repository) or "the repository"
    changelog = _url(report.changelog)
    status = report.notes_status
    facts = {
        "no_releases": f"{repo} publishes no GitHub releases",
        "no_repository": "the registry names no source repository, so no release notes",
        "not_github": f"{repo} is not on GitHub, so its release notes were not read",
        "unavailable": f"release notes: {_line(report.notes_detail or 'GitHub did not answer')}",
    }
    found = [facts[status]] if status in facts else []
    if status == "ok" and (missing := sum(1 for item in items if not item.blocks)):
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
