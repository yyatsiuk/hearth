"""Join registry versions with GitHub release notes into a report; pure functions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from hearth.changes.models import ChangesReport, NotesStatus, Release, Target
from hearth.changes.versions import (
    drop_superseded,
    numbers,
    order_within_lines,
    same_version,
    split_tag,
    tag_version,
)
from hearth.engine.changes.registry import Package, Published
from hearth.engine.changes.releases import GitHubRelease


@dataclass(frozen=True, slots=True)
class Notes:
    """What the GitHub side produced for a report."""

    status: NotesStatus
    releases: tuple[GitHubRelease, ...] = ()
    detail: str | None = None
    # The oldest release read when paging stopped before reaching `since`.
    read_back_to: datetime | None = None
    next_url: str | None = None
    pages_left: int = 0


def start_of(since: date) -> datetime:
    return datetime.combine(since, time.min, UTC)


def newest_first(published: datetime, version: str) -> tuple[date, tuple[int, ...], datetime]:
    """Order by day, then by version: react published 19.3.1 and the backports 19.0.9,
    19.2.9 and 19.1.10 within eight minutes (2026-10-14); the reply shows days, and the
    newest release, whose notes are kept first, should be 19.3.1, not the last backport.
    """
    return published.astimezone(UTC).date(), numbers(version), published


def _match(
    version: str, target: Target, releases: tuple[GitHubRelease, ...]
) -> GitHubRelease | None:
    # The tag first; some projects tag `release-2.0` and title the release `v2.0.0`.
    for by_name in (False, True):
        for release in releases:
            if (
                by_name
                and split_tag(release.tag)
                and not tag_version(release.tag, target.name, pypi=target.ecosystem == "pypi")
            ):
                continue  # a sibling package may title its release with just the version
            tagged = tag_version(
                release.name if by_name else release.tag,
                target.name,
                pypi=target.ecosystem == "pypi",
            )
            if tagged is not None and same_version(tagged, version):
                return release
    return None


def registry_report(
    target: Target,
    since: date,
    package: Package,
    notes: Notes,
    *,
    sources: tuple[str, ...],
    repository: str | None,
    fetched_at: datetime,
) -> ChangesReport:
    current = next((p for p in package.versions if p.version == package.current), None)
    include_pre = current is not None and current.prerelease
    recent = [p for p in package.versions if p.published >= start_of(since)]
    installable = [p for p in recent if not p.yanked]
    if include_pre:
        selected, skipped_pre = drop_superseded(
            installable, lambda p: p.version, lambda p: p.prerelease
        )
    else:
        selected = [p for p in installable if not p.prerelease]
        skipped_pre = len(installable) - len(selected)
    kept = sorted(selected, key=lambda p: newest_first(p.published, p.version), reverse=True)
    return ChangesReport(
        target=target,
        since=since,
        fetched_at=fetched_at,
        current=package.current,
        current_published=current.published if current else None,
        releases=tuple(
            _release(p, target, notes) for p in order_within_lines(kept, lambda p: p.version)
        ),
        prereleases_included=include_pre,
        skipped_prereleases=skipped_pre,
        skipped_yanked=sum(1 for p in recent if p.yanked),
        sources=sources,
        repository=repository,
        notes_status=notes.status,
        notes_detail=notes.detail,
        changelog=package.changelog,
        github_read_back_to=notes.read_back_to,
    )


def _release(published: Published, target: Target, notes: Notes) -> Release:
    found = _match(published.version, target, notes.releases)
    reason = None
    if not found:
        if notes.status == "unavailable":
            reason = notes.detail or "GitHub did not answer"
        elif notes.status == "not_github":
            reason = "the repository is not on GitHub"
        elif notes.status == "no_repository":
            reason = "the registry names no source repository"
        elif notes.read_back_to:
            reason = "GitHub release-list page limit"
    return Release(
        version=published.version,
        published=published.published,
        tag=found.tag if found else None,
        notes_error=reason,
        notes=(found.notes or None) if found else None,
        url=found.url if found else None,
        prerelease=published.prerelease,
        deprecated=published.deprecated,
    )


def _current(releases: tuple[GitHubRelease, ...]) -> GitHubRelease | None:
    """The highest stable version; tags with a package prefix belong to sibling packages."""
    stable = [r for r in releases if not r.prerelease]
    own = [r for r in stable if (split := split_tag(r.tag)) is not None and not split[0]]
    pool = own or stable
    if pool:
        return max(pool, key=lambda r: (numbers(r.tag), r.published))
    # No stable release was read: the newest pre-release is what the project ships.
    return max(releases, key=lambda r: r.published) if releases else None


def github_report(
    target: Target, since: date, notes: Notes, *, sources: tuple[str, ...], fetched_at: datetime
) -> ChangesReport:
    current = _current(notes.releases)
    include_pre = current is not None and current.prerelease
    recent = sorted(
        (r for r in notes.releases if r.published >= start_of(since)),
        key=lambda r: newest_first(r.published, r.tag),
        reverse=True,
    )
    if include_pre:
        kept, skipped_pre = drop_superseded(recent, lambda r: r.tag, lambda r: r.prerelease)
    else:
        kept = [r for r in recent if not r.prerelease]
        skipped_pre = len(recent) - len(kept)
    return ChangesReport(
        target=target,
        since=since,
        fetched_at=fetched_at,
        current=current.tag if current else None,
        current_published=current.published if current else None,
        releases=tuple(
            Release(
                version=r.tag,
                published=r.published,
                tag=r.tag,
                notes=r.notes or None,
                url=r.url,
                prerelease=r.prerelease,
            )
            for r in order_within_lines(kept, lambda r: r.tag)
        ),
        prereleases_included=include_pre,
        skipped_prereleases=skipped_pre,
        sources=sources,
        repository=f"https://github.com/{target.name}",
        notes_status=notes.status,
        notes_detail=notes.detail,
        github_read_back_to=notes.read_back_to,
    )
