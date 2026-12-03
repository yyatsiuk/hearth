"""Version lists with release dates from the PyPI index and the npm registry; pure parsers.

PyPI: the Index API (PEP 691 JSON with PEP 700 upload times) lists every file with its
upload time and yanked flag. The JSON API's `releases` key holds the same, but PyPI's
documentation marks it deprecated in favour of the Index API, and the index is smaller
(measured 2026-11-18: fastapi 395 KB against 602 KB, pydantic 1.34 MB against 1.90 MB,
numpy 2.88 MB against 3.79 MB). Project links come from the release's own JSON, which has
no file list. npm: only the full package document has publish times (`time`); the
abbreviated install document has none, so the full one is read (react 7 MB, vite 39 MB).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field

PYPI_INDEX_ACCEPT = "application/vnd.pypi.simple.v1+json"
# Labels a project uses for its repository and its changelog in PyPI project URLs.
_REPOSITORY_LABELS = ("source", "source code", "repository", "code", "github", "homepage", "home")
_CHANGELOG = re.compile(r"change\s*log|changes|release\s*notes|releases|history|news", re.I)
_FUNDING = re.compile(r"fund|sponsor|donat", re.I)
# github.com paths whose first segment is a site area, not an owner.
_NOT_OWNERS = {"sponsors", "orgs", "users", "settings", "marketplace", "topics"}


@dataclass(frozen=True, slots=True)
class Published:
    version: str
    published: datetime
    prerelease: bool
    yanked: bool = False
    deprecated: bool = False


@dataclass(frozen=True, slots=True)
class Package:
    versions: tuple[Published, ...]
    current: str | None
    repository: str | None = None
    changelog: str | None = None
    # Why the project links could not be read; the versions and dates still stand.
    links_error: str | None = None


def when(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


class _IndexFile(BaseModel):
    filename: str
    upload_time: str | None = Field(default=None, alias="upload-time")
    # PEP 691: false, true, or a non-empty reason string (which also means yanked).
    yanked: bool | str = False


class _Index(BaseModel):
    versions: tuple[str, ...] = ()
    files: tuple[_IndexFile, ...] = ()


def pypi_index_url(name: str) -> str:
    return f"https://pypi.org/simple/{re.sub(r'[-_.]+', '-', name).lower()}/"


def pypi_metadata_url(name: str, version: str) -> str:
    return f"https://pypi.org/pypi/{quote(name, safe='')}/{quote(version, safe='')}/json"


def _file_version(filename: str) -> Version | None:
    try:
        if filename.endswith(".whl"):
            return parse_wheel_filename(filename)[1]
        return parse_sdist_filename(filename)[1]
    except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion):
        # Old eggs, installers and zip sdists with free-form names; none are recent releases.
        return None


def parse_pypi_index(payload: bytes) -> tuple[Published, ...]:
    index = _Index.model_validate_json(payload)
    names: dict[Version, str] = {}
    for text in index.versions:
        try:
            names.setdefault(Version(text), text)
        except InvalidVersion:
            continue
    files: dict[Version, list[_IndexFile]] = {}
    for entry in index.files:
        version = _file_version(entry.filename)
        if version is not None:
            files.setdefault(version, []).append(entry)
    result = []
    for version, entries in files.items():
        times = [when(e.upload_time) for e in entries if e.upload_time]
        if not times:
            continue
        result.append(
            Published(
                version=names.get(version, str(version)),
                published=min(times),
                prerelease=version.is_prerelease,
                # A release is yanked as a whole; a single yanked wheel leaves it installable.
                yanked=all(e.yanked is True or isinstance(e.yanked, str) for e in entries),
            )
        )
    return tuple(sorted(result, key=lambda p: p.published, reverse=True))


def pypi_current(versions: tuple[Published, ...]) -> str | None:
    """PyPI's latest version: the highest release that is not yanked, stable before pre."""
    candidates = [p for p in versions if not p.yanked]
    if not candidates:
        return None
    return max(candidates, key=lambda p: (not p.prerelease, Version(p.version))).version


class _Info(BaseModel):
    home_page: str | None = None
    project_urls: dict[str, str] | None = None


class _Metadata(BaseModel):
    info: _Info


def parse_pypi_metadata(payload: bytes) -> tuple[str | None, str | None]:
    """The repository URL (a GitHub one first) and the changelog link from project URLs."""
    info = _Metadata.model_validate_json(payload).info
    labelled = [
        (label.strip().lower(), url)
        for label, url in (info.project_urls or {}).items()
        # A funding link points at github.com/sponsors/<user>, which is no repository.
        if not _FUNDING.search(label)
    ]
    if info.home_page:
        labelled.append(("home", info.home_page))
    ranked = sorted(
        (
            (_REPOSITORY_LABELS.index(label) if label in _REPOSITORY_LABELS else 99, url)
            for label, url in labelled
        ),
        key=lambda item: item[0],
    )
    github = [url for _, url in ranked if github_repo(url)]
    named = [url for rank, url in ranked if rank < _REPOSITORY_LABELS.index("homepage")]
    repository = github[0] if github else (named[0] if named else None)
    changelog = next((url for label, url in labelled if _CHANGELOG.search(label)), None)
    return repository, changelog


class _NpmVersion(BaseModel):
    model_config = ConfigDict(frozen=True)
    deprecated: str | bool | None = None


class _Packument(BaseModel):
    tags: dict[str, str] = Field(default_factory=dict, alias="dist-tags")
    time: dict[str, str] = Field(default_factory=dict)
    versions: dict[str, _NpmVersion] = Field(default_factory=dict)
    repository: str | dict[str, object] | None = None


def npm_url(name: str) -> str:
    return "https://registry.npmjs.org/" + quote(name, safe="@")


def parse_npm(payload: bytes) -> Package:
    document = _Packument.model_validate_json(payload)
    versions = []
    # `time` keeps entries for unpublished versions; only versions still listed count.
    for version, entry in document.versions.items():
        stamp = document.time.get(version)
        if not stamp:
            continue
        versions.append(
            Published(
                version=version,
                published=when(stamp),
                # Semantic versioning marks a pre-release with a hyphen; `+` is build data.
                prerelease="-" in version.split("+", 1)[0],
                deprecated=bool(entry.deprecated),
            )
        )
    repository = document.repository
    if isinstance(repository, dict):
        url = repository.get("url")
        repository = url if isinstance(url, str) else None
    return Package(
        versions=tuple(sorted(versions, key=lambda p: p.published, reverse=True)),
        current=document.tags.get("latest"),
        repository=repository,
    )


_SHORTHAND = re.compile(r"(?:github:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def github_repo(url: str | None) -> str | None:
    """`owner/repo` from the URL forms registries carry, or None when not on GitHub."""
    if not url:
        return None
    text = url.strip()
    if match := _SHORTHAND.fullmatch(text):
        return _repo(match[1], match[2])
    text = re.sub(r"^git\+", "", text)
    text = re.sub(r"^git@github\.com:", "https://github.com/", text)
    parts = urlsplit(text)
    if (parts.hostname or "").lower() not in {"github.com", "www.github.com"}:
        return None
    segments = [s for s in parts.path.split("/") if s]
    return _repo(segments[0], segments[1]) if len(segments) >= 2 else None


def _repo(owner: str, repo: str) -> str | None:
    repo = repo.removesuffix(".git")
    if not owner or owner.lower() in _NOT_OWNERS or not repo or repo in {".", ".."}:
        return None
    return f"{owner}/{repo}"
