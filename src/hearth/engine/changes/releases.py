"""GitHub releases: parsing, tag-to-version matching and note cleanup; pure functions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, TypeAdapter

from hearth.changes.versions import looks_prerelease
from hearth.engine.changes.registry import when

PER_PAGE = 100


class _Release(BaseModel):
    tag_name: str
    name: str | None = None
    body: str | None = None
    draft: bool = False
    prerelease: bool = False
    published_at: str | None = None
    created_at: str | None = None
    html_url: str | None = None


_PAGE = TypeAdapter(tuple[_Release, ...])


@dataclass(frozen=True, slots=True)
class GitHubRelease:
    tag: str
    name: str
    published: datetime
    notes: str
    url: str | None
    prerelease: bool


def releases_url(repo: str) -> str:
    return f"https://api.github.com/repos/{repo}/releases?per_page={PER_PAGE}"


def parse_page(payload: bytes) -> tuple[GitHubRelease, ...]:
    result = []
    for item in _PAGE.validate_json(payload):
        if release := _parsed(item):
            result.append(release)
    return tuple(result)


def parse_tag(payload: bytes, tag: str) -> GitHubRelease | None:
    item = _Release.model_validate_json(payload)
    return _parsed(item) if item.tag_name == tag else None


def _parsed(item: _Release) -> GitHubRelease | None:
    stamp = item.published_at or item.created_at
    if item.draft or not stamp:
        return None
    return GitHubRelease(
        tag=item.tag_name,
        name=item.name or "",
        published=when(stamp),
        notes=clean_notes(item.body or ""),
        url=item.html_url,
        # Maintainers sometimes publish v2.0.0-rc.1 without the pre-release flag.
        prerelease=item.prerelease or looks_prerelease(item.tag_name),
    )


def next_page(headers: Mapping[str, str]) -> str | None:
    match = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("link", ""))
    if not match:
        return None
    parts = urlsplit(match[1])
    # Paging must stay on the API origin; any other host is refused, not followed.
    if parts.scheme != "https" or parts.hostname != "api.github.com":
        raise ValueError("GitHub pagination left its API host")
    return match[1]


def clean_notes(body: str) -> str:
    """The notes as written, without template comments and contributor credits."""
    text = re.sub(r"<!--.*?-->", "", body.replace("\r\n", "\n"), flags=re.S)
    kept: list[str] = []
    skipping = False
    for line in text.split("\n"):
        heading = re.match(r"\s*#{1,6}\s+(.*)", line)
        if heading:
            # GitHub's generated "New Contributors" section credits people, not changes.
            skipping = heading[1].strip().lower() == "new contributors"
        if skipping or re.search(r"made their first contribution", line, re.I):
            continue
        kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
