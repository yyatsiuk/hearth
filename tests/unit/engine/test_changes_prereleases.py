"""Only missing migration material from the same package and final version is inherited."""

import json
from datetime import date

import pytest

from hearth.changes.models import Target
from hearth.changes.render import render_changes
from hearth.engine.changes import read
from tests.unit.engine.test_changes_sources import (
    INDEX,
    PAGES,
    SINCE,
    _engine,
    _file,
    _json,
    _pypi_api,
    _release,
    pypi_index,
)


@pytest.mark.parametrize("own_section", [False, True])
async def test_stable_gets_its_beta_migration_part_with_origin_even_under_a_cut(
    own_section: bool,
) -> None:
    own = "New interface" if not own_section else "## Migration\nUse the final interface"
    page = [
        _release("release_v2.0.0", "2026-04-01T00:00:00Z", own + "\n\n" + "Details " * 300),
        _release(
            "rel_2_0_0b1",
            "2025-11-24T00:00:00Z",
            " # 2.0.0b1\n  ##\tMigration\n### Client\n* Set the connection mode\n"
            "## Fixes\n* patched a typo",
            name="2.0.0b1",
            prerelease=True,
        ),
        _release(
            "plugin@2.0.0b1",
            "2026-01-03T00:00:00Z",
            "## Breaking changes\nSibling only",
            name="2.0.0b1",
            prerelease=True,
        ),
        _release("v2.0.1b1", "2026-01-02T00:00:00Z", "## Breaking changes\nDifferent patch"),
    ]
    api = _pypi_api(_json(json.dumps(page).encode()))
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    reply = render_changes(report, 1500)
    assert len(reply) <= 1500
    assert "Sibling only" not in reply and "Different patch" not in reply
    assert "patched a typo" not in reply
    assert "## 2.0.0 · " in reply
    if own_section:
        assert "Use the final interface" in reply and "2.0.0b1" not in reply
    else:
        assert "from pre-release 2.0.0b1" in reply and "Set the connection mode" in reply


async def test_paging_past_cutoff_for_a_known_prerelease() -> None:
    index = json.loads(pypi_index())
    index["versions"].append("2.0.0b1")
    index["files"].append(_file("demo_lib-2.0.0b1.tar.gz", "2025-09-01T00:00:00Z"))
    first = [
        _release("v2.0.0", "2026-04-01T00:00:00Z", "First stable build"),
        _release("v1.1.0", "2025-11-10T00:00:00Z", "Fixes"),
    ]
    second = [
        _release(
            "v2.0.0b1",
            "2025-09-01T00:00:00Z",
            "This is a breaking change: select a driver before connecting.",
        )
    ]
    api = _pypi_api(_json(json.dumps(first).encode(), {"link": f'<{PAGES}2>; rel="next"'}))
    api.answers[INDEX] = _json(json.dumps(index).encode())
    api.answers[PAGES + "2"] = _json(json.dumps(second).encode())
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), SINCE)
    reply = render_changes(report)
    assert "from pre-release 2.0.0b1" in reply
    assert "select a driver before connecting" in reply and "## 2.0.0b1 ·" not in reply


async def test_npm_sibling_with_punctuation_cannot_supply_stable_or_beta_notes() -> None:
    registry = "https://registry.npmjs.org/demo-lib"
    api = _pypi_api(
        _json(
            json.dumps(
                [
                    _release(
                        "demo.lib@2.0.0", "2026-04-01T00:00:00Z", "Other package", name="2.0.0"
                    ),
                    _release(
                        "demo.lib@2.0.0-rc.1",
                        "2026-03-01T00:00:00Z",
                        "## Breaking changes\nOther beta",
                        name="2.0.0-rc.1",
                    ),
                ]
            ).encode()
        )
    )
    api.answers[registry] = _json(
        json.dumps(
            {
                "dist-tags": {"latest": "2.0.0"},
                "versions": {"2.0.0": {}},
                "time": {"2.0.0": "2026-04-01T00:00:00Z"},
                "repository": "demo-org/demo-lib",
            }
        ).encode()
    )
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="npm", name="demo-lib"), SINCE)
    assert report.releases[0].notes is None


async def test_resolved_stable_changelog_needs_no_older_beta_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(read, "MAX_PAGES", 1)
    first = [
        _release("v1.2.0", "2026-02-01T12:00:00Z", "See [changelog](CHANGELOG.md)"),
        _release("v1.0.0", "2026-01-30T00:00:00Z", "Older fixes"),
    ]
    api = _pypi_api(_json(json.dumps(first).encode(), {"link": f'<{PAGES}2>; rel="next"'}))
    api.answers["https://raw.githubusercontent.com/demo-org/demo-lib/v1.2.0/CHANGELOG.md"] = _json(
        b"## 1.2.0\n### Breaking changes\nChoose a storage engine explicitly."
    )
    async with await _engine(api) as engine:
        report = await engine.changes(Target(ecosystem="pypi", name="demo-lib"), date(2026, 2, 1))
    assert "Choose a storage engine explicitly" in render_changes(report)
    assert report.notes_detail is None and api.requests[PAGES + "2"] == 0
