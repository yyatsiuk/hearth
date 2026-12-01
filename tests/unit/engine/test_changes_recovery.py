"""A bounded GitHub listing can leave real registry releases unread."""

import json

import httpx
import pytest

from hearth.changes.models import Target
from hearth.changes.render import render_changes
from hearth.engine.changes import read
from tests.unit.engine.test_changes_sources import (
    PAGES,
    RELEASES,
    SINCE,
    _engine,
    _json,
    _pypi_api,
    _release,
)


@pytest.mark.parametrize("tag_status", [200, 404, 503])
async def test_truncated_listing_checks_the_major_tag_and_distinguishes_unknown_notes(
    monkeypatch: pytest.MonkeyPatch, tag_status: int
) -> None:
    monkeypatch.setattr(read, "MAX_PAGES", 1)
    page = [
        _release("demo-lib@2.3.0-beta.1", "2026-06-01T00:00:00Z", "a later beta"),
        _release("demo-lib@1.2.2", "2026-03-05T00:00:00Z", ""),  # known empty
    ]
    api = _pypi_api(_json(json.dumps(page).encode(), {"link": f'<{PAGES}2>; rel="next"'}))
    tag_root = RELEASES.partition("?")[0] + "/tags/demo-lib@"
    for version in ["2.0.0", "1.2.0", "1.1.0"]:
        response = _release(f"demo-lib@{version}", "2026-02-01T00:00:00Z", "Historical notes")
        api.answers[tag_root + version] = lambda response=response: httpx.Response(
            tag_status, json=response
        )
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    text = render_changes(report)
    assert api.requests[tag_root + "2.0.0"] == 1
    assert "Without release notes: 1.2.2 (2026-03-05)" in text
    if tag_status == 200:
        assert "## 2.0.0 · 2026-04-01\nHistorical notes" in text
    else:
        assert "could not be read" in text and f"HTTP {tag_status}" in text
        assert "releases have no GitHub release notes" in text
        assert "1 of the 4 releases have no GitHub release notes" in text


async def test_failed_later_page_keeps_notes_already_read() -> None:
    api = _pypi_api(
        _json(
            json.dumps(
                [_release("release_v2.0.0", "2026-04-01T00:00:00Z", "Published notes")]
            ).encode(),
            {"link": f'<{PAGES}2>; rel="next"'},
        )
    )
    api.answers[PAGES + "2"] = lambda: httpx.Response(503)
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    text = render_changes(report)
    assert "## 2.0.0 · 2026-04-01\nPublished notes" in text
    assert "could not be read (GitHub answered HTTP 503)" in text
    assert "Without release notes" not in text


async def test_partial_repository_listing_is_a_lower_bound() -> None:
    api = _pypi_api(
        _json(
            json.dumps([_release("v2.0", "2026-04-01T00:00:00Z", "Published notes")]).encode(),
            {"link": f'<{PAGES}2>; rel="next"'},
        )
    )
    api.answers[PAGES + "2"] = lambda: httpx.Response(503)
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert "at least 1" in render_changes(report)
    assert "HTTP 503" in render_changes(report)
