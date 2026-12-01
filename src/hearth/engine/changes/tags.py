"""Look up high-priority tags beyond an incomplete release listing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import quote

from hearth.changes.models import ChangesReport
from hearth.changes.versions import release_kind, tag_version
from hearth.engine.changes.releases import GitHubRelease

# A long canary history must not cost one anonymous request per registry version.
MAX_TAGS = 4


@dataclass(frozen=True, slots=True)
class TagFailure:
    reason: str
    stop: bool = False


async def recover_tags(
    report: ChangesReport,
    listing: tuple[GitHubRelease, ...],
    repo: str,
    read: Callable[[str, str], Awaitable[GitHubRelease | TagFailure]],
) -> tuple[ChangesReport, bool]:
    # Reuse the actual package tag spelling, including any scope or monorepo prefix.
    prefix = next(
        (
            r.tag.removesuffix(v)
            for r in listing
            if (v := tag_version(r.tag, report.target.name, pypi=report.target.ecosystem == "pypi"))
            and r.tag.endswith(v)
        ),
        None,
    )
    if prefix is None:
        return report, True
    releases = list(report.releases)
    missing = [i for i, r in enumerate(releases) if r.notes_error and not r.prerelease]
    priority = {"major": 0, "minor": 1, "patch": 2, "prerelease": 3}
    missing.sort(
        key=lambda i: (
            releases[i].version != report.current,
            priority[release_kind(releases[i].version)],
        )
    )
    sources = list(report.sources)
    cacheable = True
    for i in missing[:MAX_TAGS]:
        release = releases[i]
        tag = prefix + release.version
        url = f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag, safe='@')}"
        sources.append(url)
        found = await read(url, tag)
        if isinstance(found, TagFailure):
            releases[i] = release.model_copy(update={"notes_error": found.reason})
            if found.stop:
                cacheable = False
                break
        else:
            releases[i] = release.model_copy(
                update={
                    "tag": found.tag,
                    "notes": found.notes or None,
                    "url": found.url,
                    "notes_error": None,
                }
            )
    return report.model_copy(
        update={"releases": tuple(releases), "sources": tuple(sources)}
    ), cacheable
