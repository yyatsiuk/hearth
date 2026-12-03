"""Registry and GitHub payloads become one report: versions, dates, notes and what is missing.

The payloads are synthetic, in the shapes the APIs documented and returned on 2026-11-18
(PyPI Index API 1.4 with upload times, npm full package documents, GitHub releases v3).
"""

import json
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime

import httpx
import pytest

from hearth.changes.models import Target
from hearth.changes.versions import looks_prerelease, tag_version
from hearth.engine import Engine
from hearth.engine.changes import read
from hearth.engine.changes.assemble import Notes, registry_report
from hearth.engine.changes.read import ChangesReader
from hearth.engine.changes.registry import (
    github_repo,
    parse_npm,
    parse_pypi_index,
    parse_pypi_metadata,
    pypi_current,
)
from hearth.engine.changes.releases import clean_notes, parse_page
from hearth.engine.direct.client import DirectClient
from tests.support.engine_defaults import NullCache, SchemeGate

SINCE = date(2025, 12, 1)
INDEX = "https://pypi.org/simple/demo-lib/"
METADATA = "https://pypi.org/pypi/demo-lib/2.0.0/json"
RELEASES = "https://api.github.com/repos/demo-org/demo-lib/releases?per_page=100"


def _file(name: str, uploaded: str, yanked: bool | str = False) -> dict[str, object]:
    return {
        "filename": name,
        "url": "https://files.example/" + name,
        "hashes": {"sha256": "0" * 64},
        "upload-time": uploaded,
        "yanked": yanked,
    }


def pypi_index() -> bytes:
    files = [
        _file("demo_lib-1.0.0.tar.gz", "2025-06-01T10:00:00.000000Z"),
        _file("demo_lib-1.1.0.tar.gz", "2025-12-01T00:00:00.000000Z"),
        _file("demo_lib-1.0.1.tar.gz", "2025-11-30T23:59:59.000000Z"),
        _file("demo_lib-1.2.0rc1-py3-none-any.whl", "2026-01-10T08:00:00.000000Z"),
        # The earliest file of a version is its release time.
        _file("demo_lib-1.2.0-py3-none-any.whl", "2026-02-01T12:30:00.000000Z"),
        _file("demo_lib-1.2.0.tar.gz", "2026-02-01T12:00:00.000000Z"),
        _file("demo_lib-1.2.1.tar.gz", "2026-03-01T09:00:00.000000Z", "broken wheel"),
        # One yanked file leaves the release installable.
        _file("demo_lib-1.2.2-py3-none-any.whl", "2026-03-05T09:00:00.000000Z", True),
        _file("demo_lib-1.2.2.tar.gz", "2026-03-05T09:00:00.000000Z"),
        _file("demo_lib-2.0.0.tar.gz", "2026-04-01T00:00:00.000000Z"),
        _file("demo-lib-0.1.win32.exe", "2019-01-01T00:00:00.000000Z"),
    ]
    versions = ["0.1", "1.0.0", "1.0.1", "1.1.0", "1.2.0rc1", "1.2.0", "1.2.1", "1.2.2", "2.0.0"]
    payload = {"meta": {"api-version": "1.4"}, "name": "demo-lib", "versions": versions}
    return json.dumps({**payload, "files": files}).encode()


def pypi_metadata(urls: dict[str, str] | None = None) -> bytes:
    links = {
        "Funding": "https://github.com/sponsors/someone",
        "Homepage": "https://demo.example.org",
        "Source": "https://github.com/demo-org/demo-lib",
        "Changelog": "https://demo.example.org/changes",
    }
    info = {"name": "demo-lib", "version": "2.0.0", "project_urls": links if urls is None else urls}
    return json.dumps({"info": info, "urls": []}).encode()


def _release(tag: str, published: str, body: str = "", **extra: object) -> dict[str, object]:
    return {
        "tag_name": tag,
        "name": tag,
        "body": body,
        "draft": False,
        "prerelease": False,
        "created_at": published,
        "published_at": published,
        "html_url": f"https://github.com/demo-org/demo-lib/releases/tag/{tag}",
        **extra,
    }


V2_NOTES = (
    "## Breaking changes\r\n* `old()` is gone\r\n\r\n## Features\r\n* a new thing\r\n\r\n"
    "<!-- release template -->\r\n## New Contributors\r\n"
    "* @someone made their first contribution in #12\r\n"
)


def github_page() -> bytes:
    return json.dumps(
        [
            # Published without the pre-release flag; the tag says what it is.
            _release("v2.1.0-beta.1", "2026-05-01T00:00:00Z", "beta"),
            _release("v3.0.0", "2026-04-20T00:00:00Z", "draft", draft=True),
            _release("v2.0.0", "2026-04-01T00:05:00Z", V2_NOTES),
            _release("v1.2.2", "2026-03-05T10:00:00Z", "* fixes a crash"),
            _release("v1.2.0", "2026-02-01T13:00:00Z", "* Deprecated `legacy=`"),
            # A sibling package in the same repository; it must not give 1.1.0 its notes.
            _release("plugin@1.1.0", "2025-12-01T01:00:00Z", "plugin notes"),
            _release("v1.0.0", "2025-06-01T11:00:00Z", "first"),
        ]
    ).encode()


class Api:
    """Serves fixed answers and refuses any URL or header the reader has no reason to send."""

    def __init__(self, answers: dict[str, Callable[[], httpx.Response]]) -> None:
        self.answers = answers
        self.requests: Counter[str] = Counter()

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            assert url in self.answers, f"unexpected request {url}"
            if url.startswith("https://pypi.org/simple/"):
                assert request.headers["accept"] == "application/vnd.pypi.simple.v1+json"
            if url.startswith("https://api.github.com/"):
                assert request.headers["accept"] == "application/vnd.github+json"
            self.requests[url] += 1
            return self.answers[url]()

        return httpx.MockTransport(handler)


def _json(body: bytes, headers: dict[str, str] | None = None) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(
        200, content=body, headers={"content-type": "application/json", **(headers or {})}
    )


async def _engine(api: Api) -> Engine:
    engine = Engine(cache=NullCache(), gate=SchemeGate())
    await engine.direct.close()
    engine.direct = DirectClient(engine.gate, transport=api.transport())
    return engine


def _pypi_api(github: Callable[[], httpx.Response] | None = None) -> Api:
    return Api(
        {
            INDEX: _json(pypi_index()),
            METADATA: _json(pypi_metadata()),
            RELEASES: github or _json(github_page()),
        }
    )


def test_pypi_index_dates_prereleases_and_yanked_releases() -> None:
    versions = {p.version: p for p in parse_pypi_index(pypi_index())}
    assert "0.1" not in versions  # an installer whose name does not parse
    assert versions["1.2.0"].published == datetime(2026, 2, 1, 12, tzinfo=UTC)
    assert versions["1.2.0rc1"].prerelease and not versions["1.2.0"].prerelease
    assert versions["1.2.1"].yanked and not versions["1.2.2"].yanked
    assert pypi_current(tuple(versions.values())) == "2.0.0"


def test_pypi_project_links_skip_funding_and_find_the_changelog() -> None:
    assert parse_pypi_metadata(pypi_metadata()) == (
        "https://github.com/demo-org/demo-lib",
        "https://demo.example.org/changes",
    )
    gitlab = pypi_metadata({"Source": "https://gitlab.com/demo/demo", "Docs": "https://d.example"})
    assert parse_pypi_metadata(gitlab) == ("https://gitlab.com/demo/demo", None)


def test_npm_document_keeps_published_versions_only() -> None:
    document = {
        "name": "@scope/pkg",
        "dist-tags": {"latest": "3.1.0", "next": "3.2.0-next.1"},
        "versions": {"3.0.0": {}, "3.1.0": {"deprecated": "use 3.1.1"}, "3.2.0-next.1": {}},
        "time": {
            "created": "2025-01-01T00:00:00.000Z",
            "modified": "2026-05-01T00:00:00.000Z",
            "3.0.0": "2026-01-01T00:00:00.000Z",
            "3.0.5": "2026-02-01T00:00:00.000Z",  # unpublished: listed in time only
            "3.1.0": "2026-03-01T00:00:00.000Z",
            "3.2.0-next.1": "2026-04-01T00:00:00.000Z",
        },
        "repository": {"type": "git", "url": "git+https://github.com/scope/pkg.git"},
    }
    package = parse_npm(json.dumps(document).encode())
    assert [p.version for p in package.versions] == ["3.2.0-next.1", "3.1.0", "3.0.0"]
    assert package.current == "3.1.0"
    assert package.versions[0].prerelease and package.versions[1].deprecated
    assert github_repo(package.repository) == "scope/pkg"


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("git+https://github.com/facebook/react.git", "facebook/react"),
        ("git@github.com:owner/repo.git", "owner/repo"),
        ("git://github.com/owner/repo", "owner/repo"),
        ("github:owner/repo", "owner/repo"),
        ("owner/repo", "owner/repo"),
        ("https://github.com/owner/repo/tree/main/packages/x", "owner/repo"),
        ("https://github.com/sponsors/someone", None),
        ("https://gitlab.com/owner/repo", None),
        ("bitbucket:owner/repo", None),
        (None, None),
    ],
)
def test_repository_forms(url: str | None, repo: str | None) -> None:
    assert github_repo(url) == repo


def test_tags_of_sibling_packages_and_prerelease_tags() -> None:
    assert tag_version("v1.2.3", "vite") == "1.2.3"
    assert tag_version("create-vite@9.3.4", "vite") is None
    assert tag_version("vite@7.0.0", "vite") == "7.0.0"
    assert tag_version("@vitejs/plugin-react@4.0.0", "@vitejs/plugin-react") == "4.0.0"
    assert tag_version("pydantic_core-v2.1.0", "pydantic-core") == "2.1.0"
    assert tag_version("go1.22.0", "go") is None
    for tag in ("v1.38.0-beta.0", "2.0.0rc1", "v19.3.0-canary-d5736f09", "1.0.0b2"):
        assert looks_prerelease(tag), tag
    for tag in ("v1.37.2", "0.165.0", "1.0.0.post1", "2026.11.1"):
        assert not looks_prerelease(tag), tag


def test_notes_lose_template_comments_and_contributor_credits() -> None:
    cleaned = clean_notes(V2_NOTES)
    assert "\r" not in cleaned and "template" not in cleaned
    assert "first contribution" not in cleaned and "New Contributors" not in cleaned
    assert cleaned.startswith("## Breaking changes")
    page = parse_page(github_page())
    assert [r.tag for r in page if r.prerelease] == ["v2.1.0-beta.1"]
    assert "v3.0.0" not in [r.tag for r in page]  # drafts are not releases


async def test_pypi_report_joins_registry_versions_with_github_notes() -> None:
    api = _pypi_api()
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    assert report.error is None and report.current == "2.0.0"
    assert report.current_published == datetime(2026, 4, 1, tzinfo=UTC)
    # Newest first; 1.1.0 was published at the first second of the `since` day.
    assert [r.version for r in report.releases] == ["2.0.0", "1.2.2", "1.2.0", "1.1.0"]
    assert (report.skipped_prereleases, report.skipped_yanked) == (1, 1)
    notes = {r.version: r.notes for r in report.releases}
    assert notes["2.0.0"] is not None and "`old()` is gone" in notes["2.0.0"]
    assert notes["1.1.0"] is None  # only a sibling package's tag has that version
    assert report.repository == "https://github.com/demo-org/demo-lib"
    assert report.changelog == "https://demo.example.org/changes"
    assert report.sources == (INDEX, METADATA, RELEASES)
    assert report.notes_status == "ok" and report.github_read_back_to is None


async def test_github_quota_leaves_registry_data_and_is_not_asked_again() -> None:
    reset = int(time.time()) + 1800
    until = datetime.fromtimestamp(reset, UTC).strftime("until %H:%M UTC")
    limited = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)}
    api = _pypi_api(lambda: httpx.Response(403, headers=limited, json={"message": "limit"}))
    async with await _engine(api) as engine:
        first = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
        second = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    for report in (first, second):
        assert [r.version for r in report.releases] == ["2.0.0", "1.2.2", "1.2.0", "1.1.0"]
        assert report.notes_status == "unavailable"
        assert report.notes_detail and f"quota is used up {until}" in report.notes_detail
        assert not report.cached  # a missing GitHub answer is not kept
    assert api.requests[RELEASES] == 1  # the engine's cool-down answered the second time
    assert api.requests[INDEX] == 2


async def test_answers_are_reused_for_ten_minutes() -> None:
    api = _pypi_api()
    clock = [100.0]
    async with await _engine(api) as engine:
        engine.changes_reader = ChangesReader(clock=lambda: clock[0])
        target = Target(ecosystem="pypi", name="demo-lib")
        first = await engine.changes(target, SINCE)
        clock[0] += 599
        second = await engine.changes(target, SINCE)
        clock[0] += 1
        third = await engine.changes(target, SINCE)
    assert (first.cached, second.cached, third.cached) == (False, True, False)
    assert api.requests[RELEASES] == 2


async def test_unknown_package_is_an_error_value() -> None:
    api = Api({INDEX: lambda: httpx.Response(404, json={"message": "Not Found"})})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    assert report.error == "PyPI has no public package named demo-lib (HTTP 404)"
    assert report.releases == () and report.sources == (INDEX,)


def _page(dated: dict[str, str], link: str | None) -> Callable[[], httpx.Response]:
    releases = [_release(tag, day + "T00:00:00Z") for tag, day in dated.items()]
    headers = {"link": f'<{link}>; rel="next"'} if link else {}
    return _json(json.dumps(releases).encode(), headers)


JUNE = {"v1.5.0": "2026-06-03", "v1.4.0": "2026-06-02", "v1.3.0": "2026-06-01"}
PAGES = "https://api.github.com/repositories/7/releases?per_page=100&page="


async def test_github_paging_stops_once_a_page_reaches_past_since() -> None:
    older = {"v1.2.0": "2026-01-15", "v1.1.0": "2025-11-15"}
    api = Api({RELEASES: _page(JUNE, PAGES + "2"), PAGES + "2": _page(older, PAGES + "3")})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert sum(api.requests.values()) == 2 and report.github_read_back_to is None
    assert report.current == "v1.5.0"
    assert [r.version for r in report.releases] == ["v1.5.0", "v1.4.0", "v1.3.0", "v1.2.0"]


async def test_github_paging_stops_at_the_page_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "MAX_PAGES", 2)
    may = {"v1.2.0": "2026-05-23", "v1.1.0": "2026-05-22"}
    api = Api({RELEASES: _page(JUNE, PAGES + "2"), PAGES + "2": _page(may, PAGES + "3")})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert sum(api.requests.values()) == 2
    assert report.github_read_back_to == datetime(2026, 5, 22, tzinfo=UTC)


async def test_repository_without_releases_and_with_none_since() -> None:
    api = Api({RELEASES: _json(b"[]")})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert report.notes_status == "no_releases" and report.releases == ()
    # No release since the date: neither the project links nor GitHub are asked for.
    api = Api({INDEX: _json(pypi_index())})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), date(2026, 5, 1))
    assert report.notes_status == "not_needed" and report.releases == ()
    assert report.current == "2.0.0" and list(api.requests) == [INDEX]


async def test_unreadable_project_links_keep_the_versions() -> None:
    api = Api({INDEX: _json(pypi_index()), METADATA: lambda: httpx.Response(503)})
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    assert report.error is None and len(report.releases) == 4
    assert report.notes_status == "unavailable"
    assert report.notes_detail == "project links: PyPI answered HTTP 503"


def test_releases_of_one_day_list_the_highest_version_first() -> None:
    document = {
        "dist-tags": {"latest": "19.3.1"},
        "versions": {v: {} for v in ("19.3.1", "19.2.9", "19.1.10", "19.3.0")},
        "time": {
            "19.3.1": "2026-10-14T16:47:15.290Z",
            "19.2.9": "2026-10-14T16:54:43.794Z",
            "19.1.10": "2026-10-14T16:54:54.500Z",
            "19.3.0": "2026-09-09T10:00:00.000Z",
        },
    }
    package = parse_npm(json.dumps(document).encode())
    report = registry_report(
        Target(ecosystem="npm", name="react"),
        SINCE,
        package,
        Notes("not_needed"),
        sources=(),
        repository=None,
        fetched_at=datetime.now(UTC),
    )
    assert [r.version for r in report.releases] == ["19.3.1", "19.2.9", "19.1.10", "19.3.0"]


def test_superseded_prereleases_dropped_when_current_is_a_prerelease() -> None:
    document = {
        "dist-tags": {"latest": "3.0.0-beta.1"},
        "versions": {
            "3.0.0-beta.1": {},
            "2.0.0": {},
            "2.0.0-rc.1": {},
            "2.0.0-beta.1": {},
        },
        "time": {
            "3.0.0-beta.1": "2026-04-01T00:00:00Z",
            "2.0.0": "2026-03-01T00:00:00Z",
            "2.0.0-rc.1": "2026-02-20T00:00:00Z",
            "2.0.0-beta.1": "2026-02-10T00:00:00Z",
        },
    }
    package = parse_npm(json.dumps(document).encode())
    report = registry_report(
        Target(ecosystem="npm", name="demo"),
        SINCE,
        package,
        Notes("not_needed"),
        sources=(),
        repository=None,
        fetched_at=datetime.now(UTC),
    )
    assert report.prereleases_included
    assert [r.version for r in report.releases] == ["3.0.0-beta.1", "2.0.0"]
    assert report.skipped_prereleases == 2


def test_a_late_upload_does_not_reverse_versions_within_a_line() -> None:
    document = {
        "dist-tags": {"latest": "2.1.10"},
        "versions": {v: {} for v in ("2.1.9", "2.0.4", "2.1.10")},
        "time": {
            "2.1.9": "2026-05-03T00:00:00Z",
            "2.0.4": "2026-05-02T00:00:00Z",
            "2.1.10": "2026-05-01T00:00:00Z",
        },
    }
    report = registry_report(
        Target(ecosystem="npm", name="demo"),
        SINCE,
        parse_npm(json.dumps(document).encode()),
        Notes("not_needed"),
        sources=(),
        repository=None,
        fetched_at=datetime.now(UTC),
    )
    assert [r.version for r in report.releases] == ["2.1.10", "2.0.4", "2.1.9"]
