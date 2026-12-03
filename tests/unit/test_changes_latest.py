"""`changes` without `since` answers "what is the latest release" briefly, and a runtime's
name gives its release record (changes/latest.py)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from mcp.types import CallToolResult

from hearth.changes.latest import render_latest, render_runtime
from hearth.changes.models import ChangesReport, Release, Target
from hearth.changes.runtime_reading import RuntimeReport
from hearth.changes.runtime_releases import GO, NODE, PHP, SPECS, RuntimeRecord
from hearth.changes.runtime_releases import Release as RuntimeRelease
from hearth.changes.target import default_since
from hearth.daemon.schemas import ChangesRequest
from hearth.mcp import server as mcp_server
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
    assert not seen[0].changelogs and seen[1].changelogs
    assert seen[1].since == date(2026, 1, 1) and "A change described at length" in full
    go = _text(await mcp_server.server.call_tool("changes", {"target": "Go"}))
    assert asked == ["go"] and len(seen) == 2
    assert go.split("\n\n")[1] == "Latest stable Go: 1.27.4, released 2026-11-10"
    assert go.endswith("Release notes: https://go.dev/doc/devel/release")


def test_runtime_since_and_max_chars_notices_on_cli_and_mcp() -> None:
    php_latest = RuntimeRelease(version="8.6.0", date="2026-11-19", line="8.6")
    php_report = RuntimeReport(
        name="php",
        record=RuntimeRecord(spec=SPECS["php"], latest=php_latest, lines=(php_latest,)),
        read_at="2026-11-27 04:00 UTC",
        sources=(PHP,),
    )
    # Without since or max_chars: no notice line.
    plain = render_runtime(php_report, source="cli")
    assert "Note:" not in plain and plain.endswith("https://www.php.net/ChangeLog-8.php")
    # With --since on CLI: one line explains it was not applied and prints the scrape command.
    cli_since = render_runtime(php_report, since="2024-11-01", source="cli")
    note = cli_since.splitlines()[-1]
    assert note.startswith("Note: --since 2024-11-01 was not applied")
    assert (
        "hearth scrape --query 'changes since 2024-11-01' https://www.php.net/ChangeLog-8.php"
        in note
    )
    # On MCP: uses MCP wording and JSON arguments.
    mcp_since = render_runtime(php_report, since="2024-11-01", source="mcp")
    assert mcp_since.splitlines()[-1].startswith("Note: since=2024-11-01 was not applied")
    assert '"url": "https://www.php.net/ChangeLog-8.php"' in mcp_since
    assert '"query": "changes since 2024-11-01"' in mcp_since
    # Runtime backed by GitHub releases (node) points at `changes github:nodejs/node`.
    node_latest = RuntimeRelease(version="26.2.1", date="2026-11-10", line="26")
    node_report = RuntimeReport(
        name="node",
        record=RuntimeRecord(spec=SPECS["node"], latest=node_latest, lines=(node_latest,)),
        read_at="2026-11-27 04:00 UTC",
        sources=(NODE,),
    )
    node_cli = render_runtime(node_report, since="2024-11-01", source="cli")
    assert "hearth changes github:nodejs/node --since 2024-11-01" in node_cli.splitlines()[-1]
    # Explicit max_chars on a runtime is also reported instead of silently ignored.
    cli_max = render_runtime(php_report, max_chars=15000, source="cli")
    assert cli_max.splitlines()[-1].startswith("Note: --max-chars 15000 was not applied")
    both = render_runtime(php_report, since="2024-11-01", max_chars=15000, source="cli")
    assert "--since 2024-11-01 and --max-chars 15000 were not applied" in both.splitlines()[-1]


async def test_mcp_tool_notes_ignored_since_on_language_and_ignored_max_chars_without_since(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def changes(_request: ChangesRequest) -> ChangesReport:
        return _report(_release("3.0.0", 300), _release("2.9.1", 200))

    async def runtime(key: str) -> RuntimeReport:
        latest = RuntimeRelease(version="8.6.0", date="2026-11-19", line="8.6")
        record = RuntimeRecord(spec=SPECS[key], latest=latest, lines=(latest,))
        return RuntimeReport(
            name=key, record=record, read_at="2026-11-27 04:00 UTC", sources=(PHP,)
        )

    installed_replies(monkeypatch, changes=changes, runtime=runtime)
    # Language with since -> note says since was not applied and names the changelog scrape call.
    php = _text(
        await mcp_server.server.call_tool("changes", {"target": "php", "since": "2024-11-01"})
    )
    assert "since=2024-11-01 was not applied" in php
    assert "https://www.php.net/ChangeLog-8.php" in php
    # Language with since="latest" -> satisfied, no note.
    php_latest = _text(
        await mcp_server.server.call_tool("changes", {"target": "php", "since": "latest"})
    )
    assert "Note:" not in php_latest
    # Package without since, with explicit max_chars -> note says max_chars was not applied.
    brief_max = _text(
        await mcp_server.server.call_tool("changes", {"target": "pypi:demo", "max_chars": 15000})
    )
    assert "max_chars=15000 was not applied" in brief_max
    assert '"since": "2026-07-20"' in brief_max
    # Package without since and without max_chars -> unchanged, no note.
    brief_plain = _text(await mcp_server.server.call_tool("changes", {"target": "pypi:demo"}))
    assert "Note:" not in brief_plain


def test_previous_version_on_current_line_and_concurrent_release() -> None:
    report = _report(
        _release("2.1.9", 300),
        _release("2.0.58", 300),
        _release("2.1.3", 298),
        _release("2.1.8", 270),
    )
    text = render_latest(report, source="cli")
    assert "Previous release: 2.1.8, released 2026-09-28" in text
    assert "Also released on 2026-10-28: 2.0.58" in text
    assert "--since 2026-09-28" in text


def test_npm_current_can_be_lower_than_a_published_stable_version() -> None:
    report = _report(_release("2.1.9", 250), _release("3.0.1", 300), _release("2.1.8", 200))
    assert "Previous release: 2.1.8," in render_latest(report)


def test_no_predecessor_in_the_window_names_the_missing_line() -> None:
    report = _report(_release("2.1.9", 300), _release("2.0.58", 297))
    assert "Previous release: none on the 2.1 line since" in render_latest(report)
