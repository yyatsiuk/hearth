"""`changes` without `since` answers "what is the latest release" briefly, and a runtime's
name gives its release record (changes/latest.py)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.changes.latest import render_latest
from hearth.changes.models import ChangesReport, Release, Target
from hearth.changes.target import default_since
from hearth.daemon.schemas import ChangesRequest
from hearth.runtime_reading import RuntimeReport
from hearth.runtime_releases import GO, SPECS, RuntimeRecord
from hearth.runtime_releases import Release as RuntimeRelease
from tests.support.reply_service import installed_replies

FETCHED = datetime(2026, 11, 27, 4, 0, tzinfo=UTC)
LONG_NOTES = "* A change described at length so that the notes fill the reply. " * 40


def _release(version: str, day: int, **extra: object) -> Release:
    return Release.model_validate(
        {
            "version": version,
            "published": datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=day),
            "notes": LONG_NOTES,
            **extra,
        }
    )


def _report(*releases: Release) -> ChangesReport:
    return ChangesReport(
        target=Target(ecosystem="pypi", name="demo"),
        since=date(2025, 11, 27),
        fetched_at=FETCHED,
        current=releases[0].version,
        current_published=releases[0].published,
        releases=releases,
        sources=("https://pypi.org/simple/demo/", "https://api.github.com/repos/o/r/releases"),
        notes_status="ok",
    )


def test_the_latest_reply_is_the_current_and_previous_release_and_how_to_get_notes() -> None:
    report = _report(
        _release("3.0.0", 300), _release("3.0.0rc1", 290, prerelease=True), _release("2.9.1", 200)
    )
    reply = render_latest(report)
    assert reply.splitlines() == [
        "Changes: demo (PyPI) · current 3.0.0, released 2026-10-28",
        "Previous release: 2.9.1, released 2026-07-20",
        "Source: https://pypi.org/simple/demo/ · read 2026-11-27 04:00 UTC",
        "Release notes: call changes again with since=2026-07-20 for each release since then "
        "with its notes.",
    ]
    assert len(reply) < 500
    alone = render_latest(_report(_release("3.0.0", 300)))
    assert "Previous release: none since 2025-11-27" in alone and "since=YYYY-MM-DD" in alone


def _text(result: object) -> str:
    assert isinstance(result, CallToolResult) and not result.is_error
    return "\n".join(item.text for item in result.content if item.type == "text")


async def test_without_since_the_tool_reads_as_before_and_replies_briefly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[ChangesRequest] = []
    asked: list[str] = []

    async def changes(request: ChangesRequest) -> ChangesReport:
        seen.append(request)
        return _report(_release("3.0.0", 300), _release("2.9.1", 200))

    async def runtime(key: str) -> RuntimeReport:
        asked.append(key)
        latest = RuntimeRelease(version="1.27.4", date="2026-11-10", line="1.27")
        record = RuntimeRecord(spec=SPECS["go"], latest=latest, lines=(latest,))
        return RuntimeReport(name=key, record=record, read_at="2026-11-27 04:00 UTC", sources=(GO,))

    installed_replies(monkeypatch, changes=changes, runtime=runtime)
    brief = _text(await mcp_server.server.call_tool("changes", {"target": "pypi:demo"}))
    assert seen[0].since == default_since(date.today()) and len(brief) < 500
    assert brief.startswith("Changes: demo (PyPI) · current 3.0.0") and LONG_NOTES not in brief
    full = _text(
        await mcp_server.server.call_tool("changes", {"target": "pypi:demo", "since": "2026-01-01"})
    )
    assert seen[1].since == date(2026, 1, 1) and "A change described at length" in full
    go = _text(await mcp_server.server.call_tool("changes", {"target": "Go"}))
    assert asked == ["go"] and len(seen) == 2
    assert go.split("\n\n")[1] == "Latest stable Go: 1.27.4, released 2026-11-10"
    assert go.endswith("Release notes: https://go.dev/doc/devel/release")
