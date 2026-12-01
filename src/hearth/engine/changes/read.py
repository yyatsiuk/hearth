"""Read a package's releases through the adapters' fetch: admission, pacing and cool-down.

Every request goes through `FetchContext.fetch`, so the host policy, the pacing slot, the
private-address guard and the per-endpoint cool-down (an exhausted GitHub quota is not
asked again) apply exactly as they do to adapter reads. Linked files use GitHub's raw host.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx
from pydantic import ValidationError

from hearth.changes.changelog import Changelog, sections
from hearth.changes.models import ECOSYSTEM_NAMES, ChangesReport, Target
from hearth.engine.adapters.fetch import AdapterEndpointError, FetchContext, _github_headers
from hearth.engine.changes.assemble import Notes, github_report, registry_report, start_of
from hearth.engine.changes.changelogs import FILE_CAP, FileResult, expand
from hearth.engine.changes.prereleases import inherit, preview_start
from hearth.engine.changes.registry import (
    PYPI_INDEX_ACCEPT,
    Package,
    github_repo,
    npm_url,
    parse_npm,
    parse_pypi_index,
    parse_pypi_metadata,
    pypi_current,
    pypi_index_url,
    pypi_metadata_url,
)
from hearth.engine.changes.releases import (
    GitHubRelease,
    next_page,
    parse_page,
    parse_tag,
    releases_url,
)
from hearth.engine.changes.tags import TagFailure, recover_tags
from hearth.engine.direct import BodyTooLarge
from hearth.request_budget import RequestBudget

log = logging.getLogger(__name__)

BUDGET_S = 60.0
# The largest documents measured 2026-11-18: npm's vite 39 MB, next 32 MB; a GitHub page
# of 100 releases 0.3 MB (fastapi, vite, kubernetes).
REGISTRY_CAP = 64 * 1024 * 1024
GITHUB_PAGE_CAP = 16 * 1024 * 1024
# 300 releases; an anonymous client has 60 GitHub requests an hour for every tool.
MAX_PAGES = 3
# Measured 2026-11-18 on vite, kubernetes and fastapi: the listing is ordered by creation,
# and a release appears at most 0.51 days after one dated earlier, so paging stops once a
# page reaches a day before `since`.
ORDER_SLACK = timedelta(days=1)
CACHE_TTL_S = 600.0
# A report holds up to 300 releases' notes (nodejs/node writes about 50 KB per release).
CACHE_ENTRIES = 16
_FAILURES = (AdapterEndpointError, PermissionError, ValueError, OSError, httpx.HTTPError)


class Unavailable(Exception):
    """A source did not answer usefully; the message says why, for the reply."""


@dataclass(frozen=True, slots=True)
class _Cached:
    stored: float
    report: ChangesReport


class ChangesReader:
    """One per engine: recent answers are reused for ten minutes to spare the GitHub quota."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._cache: dict[tuple[str, date, bool], _Cached] = {}

    async def read(
        self, ctx: FetchContext, target: Target, since: date, changelogs: bool = True
    ) -> ChangesReport:
        key = (target.label, since, changelogs)
        if (hit := self._cache.get(key)) and self._clock() - hit.stored < CACHE_TTL_S:
            return hit.report.model_copy(update={"cached": True})
        reading = await _read(ctx, target, since, changelogs)
        report = reading.report
        cacheable = True
        if changelogs:
            report, cacheable = await expand(report, lambda link: _changelog(ctx, link))
            report = inherit(report, reading.listing)
        # A failure or a missing GitHub answer is not kept: the next call asks again.
        if (
            cacheable
            and report.error is None
            and report.notes_status != "unavailable"
            and reading.cacheable
        ):
            fresh = {k: v for k, v in self._cache.items() if self._clock() - v.stored < CACHE_TTL_S}
            kept = sorted(fresh.items(), key=lambda item: item[1].stored)[-(CACHE_ENTRIES - 1) :]
            self._cache = {**dict(kept), key: _Cached(self._clock(), report)}
        return report


@dataclass(frozen=True, slots=True)
class _Reading:
    report: ChangesReport
    listing: tuple[GitHubRelease, ...] = ()
    cacheable: bool = True


async def _read(ctx: FetchContext, target: Target, since: date, changelogs: bool) -> _Reading:
    fetched_at = datetime.now(UTC)
    sources: list[str] = []
    try:
        async with RequestBudget(BUDGET_S, exclude_queue=False):
            return await _collect(ctx, target, since, sources, fetched_at, changelogs)
    except Unavailable as exc:
        error = str(exc)
    except TimeoutError:
        error = f"The registry and GitHub did not answer within {BUDGET_S:.0f} s"
    except ValueError as exc:
        error = _refused(exc)
    return _Reading(
        ChangesReport(
            target=target, since=since, fetched_at=fetched_at, sources=tuple(sources), error=error
        )
    )


async def _collect(
    ctx: FetchContext,
    target: Target,
    since: date,
    sources: list[str],
    fetched_at: datetime,
    changelogs: bool,
) -> _Reading:
    if target.ecosystem == "github":
        notes = await _github(ctx, target.name, since, sources)
        report = github_report(target, since, notes, sources=tuple(sources), fetched_at=fetched_at)
        return _Reading(report, notes.releases)
    read_package = _pypi if target.ecosystem == "pypi" else _npm
    package = await read_package(ctx, target, since, sources)
    repo = github_repo(package.repository)
    notes = await _registry_notes(ctx, target, package, repo, since, sources, changelogs)
    report = registry_report(
        target,
        since,
        package,
        notes,
        sources=tuple(sources),
        repository=f"https://github.com/{repo}" if repo else package.repository,
        fetched_at=fetched_at,
    )
    cacheable = True
    if changelogs and repo and notes.read_back_to:
        report, cacheable = await recover_tags(
            report, notes.releases, repo, lambda url, tag: _tag(ctx, repo, url, tag)
        )
    return _Reading(report, notes.releases + notes.earlier_previews, cacheable and not notes.detail)


async def _tag(ctx: FetchContext, repo: str, url: str, tag: str) -> GitHubRelease | TagFailure:
    try:
        async with ctx.companion_budget(BUDGET_S, reserve_s=0.5):
            raw = await ctx.fetch(url, headers=_github_json(ctx), max_bytes=GITHUB_PAGE_CAP)
            return parse_tag(raw.body, tag) or TagFailure(
                "GitHub returned no published release for this tag"
            )
    except AdapterEndpointError as exc:
        if exc.resource.status in {404, 410}:
            return TagFailure(f"release tag not found (HTTP {exc.resource.status})")
        return TagFailure(_explain(exc, Target(ecosystem="github", name=repo)), stop=True)
    except ValidationError as exc:
        return TagFailure(_refused(exc))
    except _FAILURES as exc:
        return TagFailure(_explain(exc, Target(ecosystem="github", name=repo)), stop=True)


async def _registry_notes(
    ctx: FetchContext,
    target: Target,
    package: Package,
    repo: str | None,
    since: date,
    sources: list[str],
    changelogs: bool,
) -> Notes:
    if not any(p.published >= start_of(since) for p in package.versions):
        return Notes("not_needed")
    if package.links_error:
        return Notes("unavailable", detail=package.links_error)
    if repo is None:
        return Notes("not_github" if package.repository else "no_repository")
    try:
        return await _github(
            ctx,
            repo,
            since,
            sources,
            preview_since=(
                (lambda listing: preview_start(package.versions, target, since, listing))
                if changelogs
                else None
            ),
        )
    except Unavailable as exc:
        # The versions and dates still stand on the registry's word; only notes are missing.
        return Notes("unavailable", detail=str(exc))
    except ValueError as exc:
        return Notes("unavailable", detail=_refused(exc))


async def _pypi(ctx: FetchContext, target: Target, since: date, sources: list[str]) -> Package:
    index = pypi_index_url(target.name)
    raw = await _get(ctx, index, sources, {"Accept": PYPI_INDEX_ACCEPT}, REGISTRY_CAP, target)
    versions = await asyncio.to_thread(parse_pypi_index, raw)
    current = pypi_current(versions)
    # Project links only name where notes live; with no release since the date, none are read.
    if current is None or not any(p.published >= start_of(since) for p in versions):
        return Package(versions=versions, current=current)
    metadata = pypi_metadata_url(target.name, current)
    try:
        raw = await _get(ctx, metadata, sources, None, None, target)
        repository, changelog = await asyncio.to_thread(parse_pypi_metadata, raw)
    except (Unavailable, ValueError) as exc:
        reason = str(exc) if isinstance(exc, Unavailable) else _refused(exc)
        return Package(versions, current, links_error=f"project links: {reason}")
    return Package(versions, current, repository, changelog)


async def _npm(ctx: FetchContext, target: Target, since: date, sources: list[str]) -> Package:
    # Vite's 39 MB packument exceeded the read deadline uncompressed; both byte caps still apply.
    url = npm_url(target.name)
    raw = await _get(
        ctx,
        url,
        sources,
        {"Accept": "application/json", "Accept-Encoding": "gzip"},
        REGISTRY_CAP,
        target,
    )
    return await asyncio.to_thread(parse_npm, raw)


def _github_json(ctx: FetchContext) -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "Accept-Encoding": "gzip",
        **_github_headers(ctx),
    }


async def _github(
    ctx: FetchContext,
    repo: str,
    since: date,
    sources: list[str],
    *,
    preview_since: Callable[[list[GitHubRelease]], date] | None = None,
) -> Notes:
    url: str | None = releases_url(repo)
    found: list[GitHubRelease] = []
    target = Target(ecosystem="github", name=repo)
    cutoff = start_of(since) - ORDER_SLACK
    earlier: list[GitHubRelease] | None = None
    for _ in range(MAX_PAGES):
        if url is None:
            break
        try:
            async with ctx.companion_budget(BUDGET_S, reserve_s=0.5):
                response = await _resource(
                    ctx,
                    url,
                    sources if earlier is None else [],
                    _github_json(ctx),
                    GITHUB_PAGE_CAP,
                    target,
                )
                page = await asyncio.to_thread(parse_page, response.body)
            url = next_page(response.headers)
        except (Unavailable, ValueError, TimeoutError) as exc:
            if not found:
                if isinstance(exc, TimeoutError):
                    raise Unavailable("GitHub did not answer in time") from exc
                raise
            reason = _refused(exc) if isinstance(exc, ValueError) else str(exc)
            reason = reason or "GitHub did not answer in time"
            if earlier is not None:
                return Notes(
                    "ok",
                    tuple(found),
                    detail=f"earlier pre-release notes could not be read: {reason}",
                    earlier_previews=tuple(earlier),
                )
            return Notes("unavailable", releases=tuple(found), detail=reason)
        if earlier is None:
            found.extend(page)
        else:
            earlier.extend(r for r in page if r.prerelease)
        if not page:
            break
        oldest = min(r.published for r in page)
        if url and oldest < cutoff and preview_since:
            cutoff = start_of(preview_since(found)) - ORDER_SLACK
            preview_since = None
            # Additional pages supply only preview excerpts, cited by their release URL.
            if oldest >= cutoff:
                earlier = []
        if oldest < cutoff:
            url = None
    if not found:
        return Notes("no_releases")
    oldest_read = min(r.published for r in found)
    back_to = oldest_read if url and oldest_read >= start_of(since) - ORDER_SLACK else None
    detail = (
        "earlier pre-release notes could not be read: GitHub release-list page limit"
        if url and earlier is not None
        else None
    )
    return Notes(
        "ok",
        releases=tuple(found),
        read_back_to=back_to,
        earlier_previews=tuple(earlier or ()),
        detail=detail,
    )


async def _changelog(ctx: FetchContext, link: Changelog) -> FileResult:
    try:
        # Optional work uses only time left after the registry and release listing.
        async with ctx.companion_budget(BUDGET_S, reserve_s=0.5):
            raw = await ctx.fetch(
                link.raw, headers={"Accept-Encoding": "gzip"}, max_bytes=FILE_CAP, one_hop=True
            )
            return await asyncio.to_thread(sections, raw.body.decode("utf-8-sig"))
    except BodyTooLarge:
        return f"file exceeds the {FILE_CAP:,}-byte limit"
    except UnicodeDecodeError:
        return "file is not UTF-8 text"
    except AdapterEndpointError as exc:
        if exc.resource.status in {404, 410}:
            return f"file not found (HTTP {exc.resource.status})"
        return _explain(exc, Target(ecosystem="github", name=link.repo))
    except _FAILURES as exc:
        return _explain(exc, Target(ecosystem="github", name=link.repo))


async def _get(
    ctx: FetchContext,
    url: str,
    sources: list[str],
    headers: Mapping[str, str] | None,
    cap: int | None,
    target: Target,
) -> bytes:
    return (await _resource(ctx, url, sources, headers, cap, target)).body


async def _resource(
    ctx: FetchContext,
    url: str,
    sources: list[str],
    headers: Mapping[str, str] | None,
    cap: int | None,
    target: Target,
) -> _Response:
    sources.append(url)
    try:
        raw = await ctx.fetch(url, headers=headers, max_bytes=cap)
    except _FAILURES as exc:
        raise Unavailable(_explain(exc, target)) from exc
    return _Response(raw.body, raw.headers)


@dataclass(frozen=True, slots=True)
class _Response:
    body: bytes
    headers: Mapping[str, str]


def _refused(exc: ValueError) -> str:
    """A payload that is not the documented shape; pydantic's text quotes the payload."""
    log.info("changes payload refused: %s", type(exc).__name__)
    if isinstance(exc, ValidationError):
        return "An API answer was not in its documented shape"
    return f"An API answer could not be read: {' '.join(str(exc).split())[:300]}"


def _explain(exc: BaseException, target: Target) -> str:
    source = "GitHub" if target.ecosystem == "github" else ECOSYSTEM_NAMES[target.ecosystem]
    if isinstance(exc, AdapterEndpointError):
        return _status(exc.resource.status, exc.resource.headers, source, target)
    if isinstance(exc, PermissionError):
        return f"{source} was not asked: {exc}"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return f"{source} did not answer in time"
    kind = type(exc).__name__
    log.info("changes source failed: %s %s", source, kind)
    return f"{source} could not be read ({kind}: {' '.join(str(exc).split())[:200]})"


def _status(status: int, headers: Mapping[str, str], source: str, target: Target) -> str:
    if status in {404, 410}:
        kind = "repository" if target.ecosystem == "github" else "package"
        return f"{source} has no public {kind} named {target.name} (HTTP {status})"
    if source == "GitHub" and status in {403, 429} and headers.get("x-ratelimit-remaining") == "0":
        reset = headers.get("x-ratelimit-reset", "")
        when = (
            datetime.fromtimestamp(int(reset), UTC).strftime(" until %H:%M UTC")
            if reset.isdigit()
            else ""
        )
        return (
            f"the GitHub API quota is used up{when} (60 requests an hour without a token; "
            "[adapters.github] token_env in config raises it)"
        )
    return f"{source} answered HTTP {status}"
