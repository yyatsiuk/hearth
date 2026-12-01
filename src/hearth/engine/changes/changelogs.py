"""Expand changelog pointers in release priority order. Each attempted revision costs a slot."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace

from hearth.changes.changelog import Changelog, pointer
from hearth.changes.models import ChangesReport, Release
from hearth.changes.notes import blocks
from hearth.changes.versions import release_groups, release_kind, split_tag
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


def _from_file(release: Release, file: Changelog, body: str) -> Release:
    return release.model_copy(update={"notes": body, "changelog_url": file.address})


class _Files:
    def __init__(self, read: ReadSections) -> None:
        self.read = read
        self.files: dict[Changelog, FileResult] = {}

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
        return release.model_copy(
            update={"notes": f"{release.notes}\nChangelog section unavailable: {reason}."}
        )

    async def consolidated(self, release: Release, link: Changelog) -> Release:
        # Vite published the stable breaking sections after tagging. Only supplement a
        # major after trying the linked files, and only if HEAD actually adds such a section.
        if not release.changelog_url or any(b.section_key for b in blocks(release.notes or "")):
            return release
        head = replace(link, ref="HEAD")
        result = await self.get(head)
        body = result.get(_version(release)) if isinstance(result, dict) else None
        if body and any(b.section_key for b in blocks(body)):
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
    for group in ([newest, *majors], [*minors, *patches, *pre]):
        for i in group:
            if link := links.get(i):
                releases[i] = await files.resolve(releases[i], link, tags[link.path])
        for i in group:
            link = links.get(i)
            if (
                link
                and kinds[i] == "major"
                and link.ref == releases[i].tag
                and len(tags[link.path]) > 1
            ):
                releases[i] = await files.consolidated(releases[i], link)
    return report.model_copy(update={"releases": tuple(releases)}), files.cacheable
