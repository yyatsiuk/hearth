"""Route 2: the Internet Archive's stored copy of the same URL.

Identity is the URL itself, and a capture counts only when it recorded HTTP 200 for this page.
The availability API (https://archive.org/help/wayback_api.php) is asked first, and the archive's
index, the CDX server (https://github.com/internetarchive/wayback/tree/master/wayback-cdx-server),
when the API names no copy or fails.

The snapshot is read in `if_` mode, which serves the archived page and its archived resources
without the Wayback toolbar; the links the archive rewrote are turned back into the page's own
URLs. `id_` mode (the original bytes) was tried and rejected: on 2026-11-17 it returned a page
still compressed with the original server's encoding and no header saying so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

AVAILABILITY = "https://archive.org/wayback/available"
INDEX = "https://web.archive.org/cdx/search/cdx"
_ARCHIVE = "https://web.archive.org/web"
_STAMP = re.compile(r"^\d{14}$")
# An archive URL: the 14-digit (or shorter) capture time, an optional mode such as im_ or
# if_, then the original URL.
_ARCHIVE_URL = re.compile(r"^https?://web\.archive\.org/web/(\d{1,14})(?:[a-z]{2}_)?/(.+)$")
_ARCHIVE_LINK = re.compile(r"https?://web\.archive\.org/web/\d{1,14}(?:[a-z]{2}_)?/")


@dataclass(frozen=True, slots=True)
class Snapshot:
    timestamp: str
    original: str

    @property
    def captured(self) -> datetime:
        return datetime.strptime(self.timestamp.ljust(14, "0"), "%Y%m%d%H%M%S").replace(tzinfo=UTC)

    @property
    def page_url(self) -> str:
        return f"{_ARCHIVE}/{self.timestamp}if_/{self.original}"

    @property
    def public_url(self) -> str:
        return f"{_ARCHIVE}/{self.timestamp}/{self.original}"


class _Closest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    available: bool = False
    status: str = ""
    url: str = ""
    timestamp: str = ""


class _Snapshots(BaseModel):
    model_config = ConfigDict(extra="ignore")
    closest: _Closest | None = None


class _Availability(BaseModel):
    model_config = ConfigDict(extra="ignore")
    archived_snapshots: _Snapshots


_ROWS = TypeAdapter(list[tuple[str, str]])


def index_url(url: str) -> str:
    """The newest capture of `url` that recorded HTTP 200."""
    return (
        f"{INDEX}?url={quote(url, safe='')}"
        "&output=json&fl=timestamp,original&filter=statuscode:200&limit=-1"
    )


def availability_url(url: str) -> str:
    return f"{AVAILABILITY}?url={quote(url, safe='')}"


def _canonical(url: str) -> tuple[str, str, str]:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if parts.port and parts.port not in {80, 443}:
        host += f":{parts.port}"
    # The fields as written, in any order: a server reads the bytes it was sent, so
    # `q=East%20Bay`, `q=East+Bay` and `q=%E9` are three pages.
    query = "&".join(sorted(part for part in parts.query.split("&") if part))
    return host, parts.path.rstrip("/") or "/", query


def same_page(a: str, b: str) -> bool:
    """True when two URLs name one page: scheme, `www.`, a trailing slash, the order of
    query parameters and the fragment do not change which page it is."""
    return _canonical(a) == _canonical(b)


def snapshot_of(url: str) -> Snapshot | None:
    match = _ARCHIVE_URL.match(url)
    if (
        not match
        or not _STAMP.fullmatch(match[1])
        or not match[2].startswith(("http://", "https://"))
    ):
        return None
    snapshot = Snapshot(match[1], match[2])
    try:
        # Partial selectors and malformed timestamps cannot date an archived offer.
        _ = snapshot.captured
        if not urlsplit(snapshot.original).hostname:
            return None
    except ValueError:
        return None
    return snapshot


def parse_availability(body: bytes, url: str) -> Snapshot | None:
    """The archive's 200 capture of `url`, or None. Raises ValueError on an invalid answer."""
    try:
        answer = _Availability.model_validate_json(body)
    except ValidationError as exc:
        raise ValueError("Wayback availability answer is invalid") from exc
    closest = answer.archived_snapshots.closest
    if closest is None or not closest.available or closest.status != "200":
        return None
    snapshot = snapshot_of(closest.url)
    if (
        snapshot is None
        or not _STAMP.match(closest.timestamp)
        or snapshot.timestamp != closest.timestamp
        or not same_page(snapshot.original, url)
    ):
        return None
    return snapshot


def parse_index(body: bytes, url: str) -> Snapshot | None:
    """The index's capture of `url`, or None. Raises ValueError on an invalid answer."""
    try:
        rows = _ROWS.validate_json(body)
    except ValidationError as exc:
        raise ValueError("Wayback index answer is invalid") from exc
    # The first row names the columns.
    for timestamp, original in reversed(rows[1:]):
        snapshot = snapshot_of(f"{_ARCHIVE}/{timestamp}/{original}")
        if snapshot is not None and same_page(snapshot.original, url):
            return snapshot
    return None


def unwrap(text: str) -> str:
    """Archive links back to the page's own URLs."""
    return _ARCHIVE_LINK.sub("", text)
