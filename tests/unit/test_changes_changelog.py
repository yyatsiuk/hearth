"""Changelog pointers and release boundaries, independent of the network."""

import time

import pytest

from hearth.changes.changelog import Changelog, pointer, sections

REPO = "project/widget"
ROOT = "https://github.com/project/widget"
RAW = "https://raw.githubusercontent.com/project/widget"
LINK = f"[changelog]({ROOT}/blob/main/pkg/CHANGELOG.md)"


@pytest.mark.parametrize(
    ("note", "ref", "path"),
    [
        (f"Please refer to {LINK} for details.", "main", "pkg/CHANGELOG.md"),
        ("See [release notes](./docs/RELEASE_NOTES.md).", "v1.2", "docs/RELEASE_NOTES.md"),
        (f"{RAW}/v1.2/History.txt#version-12", "v1.2", "History.txt"),
        (f"<{ROOT}/raw/HEAD/NEWS>", "HEAD", "NEWS"),
        (
            f"## Changelog\n\n- [CHANGES.rst]({ROOT}/blob/master/CHANGES.rst?plain=1)",
            "master",
            "CHANGES.rst",
        ),
    ],
)
def test_recognised_pointers(note: str, ref: str, path: str) -> None:
    assert pointer(note, REPO, "v1.2") == Changelog(REPO, ref, path)


@pytest.mark.parametrize(
    "note",
    [
        f"Remove the legacy callback. See {LINK} for details.",
        f"{LINK}\n\n- Fix timeout handling.",
        f"[Removed legacy API]({ROOT}/blob/main/CHANGELOG.md)",
        "[changelog](https://github.com/another/widget/blob/main/CHANGELOG.md)",
        "[changelog](https://github.com/project/widget-other/blob/main/CHANGELOG.md)",
        "[changelog](https://project.example/docs/CHANGELOG.md)",
        f"[changelog]({ROOT}/compare/v1...v2)",
        f"[changelog]({ROOT}/blob/main/notes.py)",
        f"[changelog]({ROOT}/blob/main/%2e%2e/CHANGELOG.md)",
    ],
)
def test_entries_and_other_destinations_stay_untouched(note: str) -> None:
    assert pointer(note, REPO, "v1.2") is None


def test_exact_sections_stop_at_the_next_release_or_peer_heading() -> None:
    text = (
        "# Project history\n## v8.0.0 (2026-03-12)\n### Breaking changes\n* change one\n"
        "```md\n# 1.20\n```\n# 8.0.0-beta.1 (preview)\n* beta only\n"
        "## [1.20](https://example.org/diff)\n* twenty\n"
        "### [1.2]\n* two\n## 1.1\n* one\n## Credits\n* outside"
    )
    assert sections(text) == {
        "8.0.0": "### Breaking changes\n* change one\n```md\n# 1.20\n```",
        "8.0.0-beta.1": "* beta only",
        "1.20": "* twenty",
        "1.2": "* two",
        "1.1": "* one",
    }


def test_underlined_version_headings_keep_their_priority_sections() -> None:
    assert sections(
        "CHANGES\n=======\nVersion 1.2\n-----------\nBreaking changes\n~~~~~~~~~~"
        "\n* use the new API\nVersion 1.20\n------------\n* later"
    ) == {"1.2": "### Breaking changes\n* use the new API", "1.20": "* later"}


def test_a_long_dotted_heading_is_read_in_linear_time() -> None:
    """`1.1.1. ... !` took 12.7 s at 50 KB: the version pattern backtracked quadratically."""
    text = "## " + "1." * 25000 + "!\n\nbody\n\n## 1.2.3\n\nnotes\n"
    started = time.perf_counter()
    found = sections(text)
    assert time.perf_counter() - started < 1.0
    assert found == {"1.2.3": "notes"}


@pytest.mark.parametrize(
    ("heading", "version"),
    [
        ("## 1.2.3", "1.2.3"),
        ("## [v2.0.0-rc.1] - 2020", "2.0.0-rc.1"),
        ("## Release 3.4.5+build.7", "3.4.5+build.7"),
        ("## 1.2.3!", None),
        ("## 1.2.3]", "1.2.3"),
    ],
)
def test_version_headings_keep_their_matches(heading: str, version: str | None) -> None:
    found = sections(f"{heading}\n\nnotes\n")
    assert list(found) == ([version] if version else [])
