"""Expand changelog pointers in release priority order. Each attempted revision costs a slot."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace

from hearth.changes.changelog import Changelog, pointer
from hearth.changes.models import ChangesReport, Release
from hearth.changes.notes import blocks
from hearth.changes.versions import (
    numbers,
    ordered_version,
    release_groups,
    release_kind,
    split_tag,
)
from hearth.engine.changes.registry import github_repo

MAX_FILES = 3
# Vite's release-tag files measured 127 to 435 KiB. One MiB leaves growth room and keeps
# optional transfers and decoded bodies under three MiB for the whole report.
FILE_CAP = 1024 * 1024

type FileResult = (
    dict[str, str] | str
)  # Version sections, or the reason the file could not be read.
type ReadSections = Callable[[Changelog], Awaitable[FileResult]]


def _version(release: Release) -> str:
    tagged = split_tag(release.version)
    return tagged[1] if tagged else release.version


def _minor_line(tag: str) -> tuple[str, int, int, int] | None:
    if parsed := ordered_version(tag):
        prefix, number = parsed
        return prefix, number.epoch, number.major, number.minor
    # Lettered patch tags such as v1.1.1w still belong to an identifiable minor line.
    parts = numbers(tag)
    if len(parts) < 2:
        return None
    prefix, _ = split_tag(tag) or ("", tag)
    return prefix, 0, parts[0], parts[1]


def _from_file(release: Release, file: Changelog, body: str) -> Release:
    return release.model_copy(update={"notes": body, "changelog_url": file.address})


def _unavailable(release: Release, reason: str) -> Release:
    return release.model_copy(
        update={"notes": f"{release.notes}\nChangelog section unavailable: {reason}."}
    )


def _has_priority_section(body: str) -> bool:
    return any(block.section_key for block in blocks(body))


class _Files:
    def __init__(self, read: ReadSections) -> None:
        self.read = read
        self.files: dict[Changelog, FileResult] = {}
        self.by_line: dict[tuple[str, int, int, int], Changelog] = {}

    @property
    def cacheable(self) -> bool:
        return all(isinstance(index, dict) for index in self.files.values())

    async def get(self, file: Changelog) -> FileResult:
        if file not in self.files:
            if len(self.files) >= MAX_FILES:
                return "three-file read limit reached"
            self.files[file] = await self.read(file)
        return self.files[file]

    async def resolve(self, release: Release, link: Changelog, own_tags: set[str]) -> Release:
        # The first pointer in release priority order claims the line, even on a failed read.
        line = _minor_line(release.version)
        if line and self.by_line.setdefault(line, link) != link:
            return _unavailable(
                release, f"one-file read limit reached for minor line {line[2]}.{line[3]}"
            )
        version = _version(release)
        # The same cumulative file can already contain this release at another linked tag.
        # Branch pointers are independent and always keep their named revision.
        if link.ref == release.tag and link not in self.files:
            for file, index in self.files.items():
                if (
                    file.path == link.path
                    and file.ref in own_tags
                    and isinstance(index, dict)
                    and (body := index.get(version))
                ):
                    return _from_file(release, file, body)
        result = await self.get(link)
        if isinstance(result, dict):
            if body := result.get(version):
                return _from_file(release, link, body)
            reason = f"no section for {release.version}"
        else:
            reason = result
        return _unavailable(release, reason)

    def consolidated(self, release: Release, link: Changelog, own_tags: set[str]) -> Release:
        # Vite published the stable breaking sections after tagging. Another release's
        # already-read snapshot can supply them without spending a slot on HEAD.
        if not release.changelog_url or _has_priority_section(release.notes or ""):
            return release
        version = _version(release)
        for file, index in self.files.items():
            if file.path == link.path and file.ref in own_tags and isinstance(index, dict):
                body = index.get(version)
                if body and _has_priority_section(body):
                    return _from_file(release, file, body)
        head = replace(link, ref="HEAD")
        result = self.files.get(head)
        body = result.get(version) if isinstance(result, dict) else None
        if body and _has_priority_section(body):
            return _from_file(release, head, body)
        return release


async def expand(report: ChangesReport, read: ReadSections) -> tuple[ChangesReport, bool]:
    repo = github_repo(report.repository)
    if not repo:
        return report, True
    releases = list(report.releases)
    links: dict[int, Changelog] = {}
    tags: dict[str, set[str]] = defaultdict(set)
    kinds = {}
    for i, r in enumerate(releases):
        if r.notes:
            kinds[i] = release_kind(r.version, r.prerelease)
            if link := pointer(r.notes, repo, r.tag or ""):
                links[i] = link
                if link.ref == r.tag:
                    tags[link.path].add(link.ref)
    if not links:
        return report, True
    files = _Files(read)
    newest, majors, minors, patches, pre = release_groups(kinds)
    for i in (newest, *majors, *minors, *patches, *pre):
        if link := links.get(i):
            releases[i] = await files.resolve(releases[i], link, tags[link.path])
    for i in (newest, *majors):
        link = links.get(i)
        if (
            link
            and kinds[i] == "major"
            and link.ref == releases[i].tag
            and len(tags[link.path]) > 1
        ):
            releases[i] = files.consolidated(releases[i], link, tags[link.path])
    return report.model_copy(update={"releases": tuple(releases)}), files.cacheable
