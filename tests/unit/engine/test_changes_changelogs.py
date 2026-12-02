"""Bounded changelog expansion through the real engine with synthetic HTTP responses."""

import json
from datetime import date

import httpx
import pytest

from hearth.changes.models import Target
from hearth.changes.render import render_changes
from hearth.engine.changes import read
from tests.unit.engine.test_changes_sources import RELEASES, SINCE, Api, _engine, _json, _release


async def test_three_tagged_pointers_share_one_versioned_changelog_and_report_cache() -> None:
    versions = ("8.0.0", "7.0.0", "6.0.0")
    home = "https://github.com/demo-org/demo-lib"
    releases = [
        _release(
            f"v{v}",
            "2026-03-01T00:00:00Z",
            f"Please refer to [CHANGELOG.md]({home}/blob/v{v}/pkg/CHANGELOG.md) for details.",
        )
        for v in versions
    ]
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/v8.0.0/pkg/CHANGELOG.md"
    changelog = "\n".join(
        f"## [{v}](https://example.org/compare)\n### Breaking changes\n* use API {v}"
        for v in versions
    )
    api = Api(
        {
            RELEASES: _json(json.dumps(releases).encode()),
            raw: lambda: httpx.Response(200, text=changelog),
        }
    )
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    async with await _engine(api) as engine:
        report = await engine.changes(target, SINCE)
        cached = await engine.changes(target, SINCE)
    assert cached.cached
    assert api.requests == {RELEASES: 1, raw: 1}
    assert [r.notes for r in report.releases] == [
        f"### Breaking changes\n* use API {v}" for v in versions
    ]


async def test_file_budget_counts_failures_in_release_priority_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(read, "FILE_CAP", 256)
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/main/"
    # The recent patch between the newest release and two majors is fourth in priority.
    versions = ["4.2.1", "3.2.1", "4.0.0", "3.0.0"]
    release_notes = [
        f"See [changelog](https://github.com/demo-org/demo-lib/blob/main/pkg{i}/CHANGELOG.md)."
        for i in range(4)
    ]
    page = [
        _release(f"v{v}", f"2026-04-0{4 - i}T00:00:00Z", release_notes[i])
        for i, v in enumerate(versions)
    ]
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            raw + "pkg0/CHANGELOG.md": lambda: httpx.Response(404),
            raw + "pkg2/CHANGELOG.md": lambda: httpx.Response(200, text="## 4.0.0\n" + "X" * 256),
            raw + "pkg3/CHANGELOG.md": lambda: httpx.Response(
                200, text="## 3.0.0-beta.1\n* preview"
            ),
        }
    )
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    async with await _engine(api) as engine:
        report = await engine.changes(target, SINCE)
    assert list(api.requests) == [RELEASES, *(raw + f"pkg{i}/CHANGELOG.md" for i in (0, 2, 3))]
    reasons = ("HTTP 404", "three-file read limit", "256-byte limit", "no section for v3.0.0")
    for r, original, reason in zip(report.releases, release_notes, reasons, strict=True):
        assert r.notes and r.notes.splitlines()[0] == original
        assert len(r.notes.splitlines()) == 2 and reason in r.notes.splitlines()[1]


async def test_major_keeps_its_tagged_notes_without_a_second_read_at_head() -> None:
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/"
    blob = "https://github.com/demo-org/demo-lib/blob/"
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    tags = ("v2.0.0", "v1.0.0")
    listing = [
        _release(tag, "2026-04-01T00:00:00Z", f"See [Changelog]({blob}{tag}/NEWS.md).")
        for tag in tags
    ]
    pinned = (
        "## 2.0.0\n### Fixes\n* final fix\n"
        + "\n".join(f"* Background detail number {i}." for i in range(100))
        + "\n## 1.0.0\n### Breaking changes\n* keep this stable text"
    )
    api = Api(
        {
            RELEASES: _json(json.dumps(listing).encode()),
            raw + "v2.0.0/NEWS.md": lambda: httpx.Response(200, text=pinned),
        }
    )
    async with await _engine(api) as engine:
        brief = await engine.changes(target, SINCE, changelogs=False)
        assert "See [Changelog]" in (brief.releases[0].notes or "")
        assert list(api.requests) == [RELEASES]
        report = await engine.changes(target, SINCE)
    assert api.requests == {RELEASES: 2, raw + "v2.0.0/NEWS.md": 1}
    assert [r.changelog_url for r in report.releases] == [
        blob + "v2.0.0/NEWS.md",
        blob + "v2.0.0/NEWS.md",
    ]
    for caller in ("cli", "mcp"):
        text = render_changes(report, 1500, source=caller)
        assert len(text) <= 1500
        assert "### Fixes\n* final fix" in text
        assert f"From changelog: {blob}v2.0.0/NEWS.md" in text
        assert f"chars left out; full notes: {blob}v2.0.0/NEWS.md]" in text
        assert "* keep this stable text" in text
        assert ("larger --max-chars" if caller == "cli" else "larger max_chars") in text


async def test_three_separate_tag_snapshots_all_get_their_linked_files() -> None:
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    versions = ("3.0.0", "2.0.0", "1.1.0")
    page = [_release("v" + v, "2026-03-01T00:00:00Z", "See [CHANGES](CHANGES).") for v in versions]
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            **{
                f"https://raw.githubusercontent.com/demo-org/demo-lib/v{v}/CHANGES": _json(
                    f"## {v}\n* the {v} fix".encode()
                )
                for v in versions
            },
        }
    )
    async with await _engine(api) as engine:
        report = await engine.changes(target, SINCE)
    assert [r.notes for r in report.releases] == [f"* the {v} fix" for v in versions]
    assert sum(api.requests.values()) == 4


async def test_major_uses_breaking_section_later_read_for_another_tag() -> None:
    versions = ("2.2.0", "2.1.0", "2.0.0", "1.0.0")
    # The newest has its own notes. Major tags rank ahead of the more recent minor.
    page = [
        _release(
            f"v{v}",
            f"2026-03-0{4 - i}T00:00:00Z",
            "* a real change" if i == 0 else "See [CHANGES](CHANGES).",
        )
        for i, v in enumerate(versions)
    ]
    files = {
        "2.0.0": "## 2.0.0\n* final fix",
        "1.0.0": "## 1.0.0\n### Breaking changes\n* remove older API",
        "2.1.0": "## 2.1.0\n* minor fix\n## 2.0.0\n### Breaking changes\n* remove old API",
    }
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/"
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            **{f"{raw}v{v}/CHANGES": _json(body.encode()) for v, body in files.items()},
        }
    )
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert list(api.requests) == [RELEASES, *(f"{raw}v{v}/CHANGES" for v in files)]
    major = report.releases[2]
    assert major.notes == "### Breaking changes\n* remove old API"
    assert major.changelog_url == "https://github.com/demo-org/demo-lib/blob/v2.1.0/CHANGES"


async def test_announcement_and_download_pointer_reads_one_file_for_the_minor() -> None:
    base = "https://github.com/demo-org/demo-lib"
    link = f"[CHANGELOG]({base}/blob/main/changes/CHANGELOG-1.2.md)"
    pointer = (
        f"See [project-announce@](https://example.org/list). "
        f"Additional binary downloads are linked in the {link}.\n\nSee the {link} for more details."
    )
    notes = [
        ("1.2.4", pointer),
        ("1.2.3", pointer),
        ("1.2.2", pointer),  # absent from the file
        ("1.2.1", pointer.replace(base, "https://github.com/other-org/demo-lib")),
        ("1.2.0", pointer + "\n\n- Fix the scheduler."),
    ]
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/main/changes/CHANGELOG-1.2.md"
    page = [_release(f"v{v}", "2026-03-01T00:00:00Z", note) for v, note in notes]
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            raw: _json(b"# v1.2.4\n## Fixes\n- First fix.\n# v1.2.3\n- Second fix."),
        }
    )
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    async with await _engine(api) as engine:
        report = await engine.changes(target, SINCE)
        assert (await engine.changes(target, SINCE)).cached
    assert api.requests == {RELEASES: 1, raw: 1}
    first, second, missing, external, substantive = report.releases
    assert first.notes == "## Fixes\n- First fix."
    assert second.notes == "- Second fix."
    assert (
        first.changelog_url == second.changelog_url == f"{base}/blob/main/changes/CHANGELOG-1.2.md"
    )
    assert (
        missing.notes
        and missing.notes.startswith(pointer)
        and "no section for v1.2.2" in missing.notes
    )
    assert external.notes == notes[3][1]
    assert substantive.notes == notes[4][1]


@pytest.mark.parametrize("status", [200, 404])
async def test_minor_line_allows_one_file_attempt_per_call(status: int) -> None:
    blob = "https://github.com/demo-org/demo-lib/blob/main/"
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/main/"

    def note(folder: str) -> str:
        return f"See [changelog]({blob}{folder}/CHANGELOG.md)."

    page = [
        _release(tag, day + "T00:00:00Z", note(folder))
        for tag, day, folder in (
            ("v1.2.3", "2026-04-02", "current"),
            ("v1.2.2", "2026-04-03", "archive"),
            ("v1.2.1", "2026-04-01", "current"),
            ("v1.20.1", "2026-04-01", "separate"),
        )
    ]
    current = raw + "current/CHANGELOG.md"
    archive = raw + "archive/CHANGELOG.md"
    separate = raw + "separate/CHANGELOG.md"
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            current: lambda: httpx.Response(
                status, text="## 1.2.3\n* Current fix\n## 1.2.1\n* First fix"
            ),
            archive: _json(b"## 1.2.2\n* Archived fix"),
            separate: _json(b"## 1.20.1\n* Separate line"),
        }
    )
    target = Target(ecosystem="github", name="demo-org/demo-lib")
    async with await _engine(api) as engine:
        report = await engine.changes(target, SINCE)
        assert api.requests == {RELEASES: 1, current: 1, separate: 1}
        releases = {r.version: r for r in report.releases}
        alternate = releases["v1.2.2"]
        assert alternate.changelog_url is None
        assert alternate.notes == (
            note("archive")
            + "\nChangelog section unavailable: one-file read limit reached for minor line 1.2."
        )
        assert releases["v1.20.1"].notes == "* Separate line"
        for tag, expected in (("v1.2.3", "* Current fix"), ("v1.2.1", "* First fix")):
            notes = releases[tag].notes
            if status == 200:
                assert notes == expected
            else:
                assert notes and notes.startswith(note("current")) and "HTTP 404" in notes
        # Only the archive pointer is in the narrower range. Its line gets a fresh allowance.
        narrower = await engine.changes(target, date(2026, 4, 3))
        assert narrower.releases[0].notes == "* Archived fix"
        assert api.requests[archive] == 1


async def test_letter_patch_tags_share_their_numeric_minor_line() -> None:
    raw = "https://raw.githubusercontent.com/demo-org/demo-lib/"
    page = [
        _release(tag, day, "See [CHANGES](CHANGES).")
        for tag, day in (("v1.1.1w", "2026-04-02T00:00:00Z"), ("v1.1.1v", "2026-04-01T00:00:00Z"))
    ]
    api = Api(
        {
            RELEASES: _json(json.dumps(page).encode()),
            raw + "v1.1.1w/CHANGES": _json(b"## 1.1.1w\n* Latest fix.\n## 1.1.1v\n* Older fix."),
        }
    )
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="github", name="demo-org/demo-lib"), SINCE)
    assert api.requests == {RELEASES: 1, raw + "v1.1.1w/CHANGES": 1}
    assert report.releases[0].notes == "* Latest fix."
    assert report.releases[1].notes == (
        "See [CHANGES](CHANGES).\nChangelog section unavailable: "
        "one-file read limit reached for minor line 1.1."
    )
