"""Wire values of the `changes` tool: what the daemon found, before any size budget."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import Field

from hearth.models import Frozen

Ecosystem = Literal["pypi", "npm", "github"]
# Where the release notes came from, or why there are none.
NotesStatus = Literal[
    "ok",  # GitHub releases were read
    "not_needed",  # no release since the date, so GitHub was not asked
    "no_releases",  # the repository publishes no GitHub releases
    "no_repository",  # the registry metadata names no repository
    "not_github",  # the repository is hosted elsewhere
    "unavailable",  # GitHub did not answer (quota, outage, policy); see notes_detail
]

ECOSYSTEM_NAMES = {"pypi": "PyPI", "npm": "npm", "github": "GitHub"}


class Target(Frozen):
    ecosystem: Ecosystem
    # A package name, or owner/repo for a GitHub repository.
    name: str

    @property
    def label(self) -> str:
        return f"{self.ecosystem}:{self.name}"


class Release(Frozen):
    version: str
    published: datetime
    # The GitHub release the notes came from; None when there is none.
    tag: str | None = None
    notes: str | None = None
    url: str | None = None
    notes_error: str | None = Field(default=None, exclude_if=lambda value: value is None)
    changelog_url: str | None = Field(default=None, exclude_if=lambda value: value is None)
    prerelease: bool = False
    # npm marks some versions deprecated; the version is still installable.
    deprecated: bool = False


class SupportEnd(Frozen):
    minor: str
    date: date
    source: str


class ChangesReport(Frozen):
    target: Target
    since: date
    fetched_at: datetime
    current: str | None = None
    current_published: datetime | None = None
    support_end: SupportEnd | None = Field(default=None, exclude_if=lambda value: value is None)
    # Releases on or after `since`, newest first, pre-releases and yanked versions removed.
    releases: tuple[Release, ...] = ()
    prereleases_included: bool = False
    inherited_notes: bool = Field(default=False, exclude_if=lambda value: not value)
    skipped_prereleases: int = 0
    skipped_yanked: int = 0
    sources: tuple[str, ...] = ()
    repository: str | None = None
    notes_status: NotesStatus = "not_needed"
    notes_detail: str | None = None
    changelog: str | None = None
    # Set when GitHub paging stopped before reaching `since`: the oldest release read.
    github_read_back_to: datetime | None = None
    cached: bool = False
    # A failure of the whole request (unknown package, registry down); nothing else is set.
    error: str | None = None
