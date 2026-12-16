import json
import re
from pathlib import Path

import pytest

from hearth.library import render_hits
from hearth.library.index import LibraryIndex
from hearth.library.layout import current, enforce_budget, include_for, mirrors, prune
from hearth.tools.caller import Surface, replying

PAGE = """---
url: "https://docs.example/guide/tasks"
title: "Tasks"
---

# Tasks

Intro.

## Task groups

A TaskGroup cancels the remaining tasks when one raises.

## Timeouts

Use timeout() around awaits.
"""


def _generation(library: Path, root: str, stamp: str, *, done: bool, size: int = 10) -> Path:
    directory = library / "docs" / "docs.example" / f"guide--{stamp}"
    directory.mkdir(parents=True)
    (directory / "mirror.json").write_text(
        json.dumps({"root": root, "refreshed_at": 1.0}), encoding="utf-8"
    )
    (directory / "index.json").write_text(json.dumps({"done": done}), encoding="utf-8")
    (directory / "001-page.md").write_text("x" * size, encoding="utf-8")
    return directory


def test_page_urls_mirror_their_named_siblings_and_folders_mirror_everything() -> None:
    assert include_for("https://docs.python.org/3/library/asyncio.html") == ("/3/library/asyncio*",)
    assert include_for("https://docs.python.org/3/library/index.html") == ("/3/library/*",)
    assert include_for("https://fastapi.tiangolo.com/tutorial/") == ("/tutorial/*",)
    assert include_for("https://example.com/") == ("/*",)
    assert include_for("https://example.com/index.html") == ("/*",)


def test_refresh_keeps_old_docs_until_the_new_generation_completes(tmp_path: Path) -> None:
    root = "https://docs.example/guide/"
    old = _generation(tmp_path, root, "20260101-000000", done=True)
    running = _generation(tmp_path, root, "20260201-000000", done=False)
    assert [m.directory for m in current(tmp_path)] == [old]
    assert prune(tmp_path) == [] and old.exists()  # a running crawl never replaces live docs
    (running / "index.json").write_text(json.dumps({"done": True}), encoding="utf-8")
    assert [m.directory for m in prune(tmp_path)] == [old]
    assert [m.directory for m in current(tmp_path)] == [running] and not old.exists()


def test_budget_evicts_least_recently_used_mirrors_whole(tmp_path: Path) -> None:
    used = _generation(tmp_path, "https://docs.example/a/", "20260101-000000", done=True, size=600)
    idle = tmp_path / "docs" / "other.example" / "b--20260101-000000"
    idle.mkdir(parents=True)
    (idle / "mirror.json").write_text(
        json.dumps({"root": "https://other.example/b/"}), encoding="utf-8"
    )
    (idle / "001-page.md").write_text("y" * 600, encoding="utf-8")
    evicted = enforce_budget(tmp_path, 800, {used: 100.0, idle: 1.0})
    assert [m.root for m in evicted] == ["https://other.example/b/"]
    assert not idle.exists() and used.exists()
    # The mirror being written is never evicted, even when it alone exceeds the budget.
    assert enforce_budget(tmp_path, 10, {}, keep=used) == [] and used.exists()
    assert [m.root for m in mirrors(tmp_path)] == ["https://docs.example/a/"]


def test_search_returns_sections_with_exact_line_ranges(tmp_path: Path) -> None:
    directory = tmp_path / "docs" / "docs.example" / "guide--20260101-000000"
    directory.mkdir(parents=True)
    page = directory / "001-tasks.md"
    page.write_text(PAGE, encoding="utf-8")
    index = LibraryIndex(tmp_path)
    hits = index.search("TaskGroup cancels", [directory]).hits
    assert hits and hits[0].heading == "Tasks > Task groups"
    lines = PAGE.splitlines()
    assert lines[hits[0].first - 1] == "## Task groups"
    assert "TaskGroup cancels" in "\n".join(lines[hits[0].first - 1 : hits[0].last])
    assert hits[0].url == "https://docs.example/guide/tasks"
    assert index.last_used() == {directory: index.last_used()[directory]}
    page.unlink()
    assert not index.search("TaskGroup", [directory]).hits  # removed pages leave the index


@pytest.fixture
def library(tmp_path: Path) -> Path:
    for site, text in (
        (
            "docs.example",
            "# Workers\n\nThe executor uses a default value.\n\n## Clocks\n\nA timeout.",
        ),
        ("other.example", "# Settings\n\nSet work_mem in session."),
    ):
        guide = tmp_path / "docs" / site / "guide"
        guide.mkdir(parents=True)
        (guide / "a.md").write_text(text, encoding="utf-8")
    return tmp_path


def _untokened(reply: str) -> str:
    """The reply with the per-reply delimiter token replaced, so two replies can be compared."""
    return re.sub(r"token=[0-9a-f]{32}", "token=T", reply)


def search(library: Path, query: str, site: str | None = None) -> str:
    result = LibraryIndex(library).search(query, library.glob("docs/*/guide"), site)
    return render_hits(query, result, library)


@pytest.mark.parametrize("qualifier", ["default", "value"])
@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_half_absent_in_scope_names_missing_word_and_next_step(
    library: Path, qualifier: str, surface: Surface
) -> None:
    with replying(surface, "library_search"):
        notice = search(library, "work_mem " + qualifier, site="docs.example")
    assert notice.startswith("No mirrored section holds 'work_mem'. ")
    assert len(notice.splitlines()) == 1
    assert ("hearth search WORDS" if surface == "cli" else 'search(query="WORDS")') in notice
    assert search(library, "work_mem " + qualifier).startswith("2 sections")


def test_index_stems_and_stop_words_still_find_sections(library: Path) -> None:
    assert search(library, "executors").startswith("1 sections for 'executors'")
    assert "[executor]" in search(library, "executors")
    assert search(library, "executor ...").startswith("1 sections for 'executor ...'")
    assert search(library, "the in").startswith("2 sections for 'the in'")
    assert search(library, "the why").startswith("No mirrored section holds 'why'.")


def test_any_word_fallback_keeps_ranked_sections_and_names_only_absent_words(library: Path) -> None:
    # Workers and Clocks are separate sections. Both must appear in the any-word answer.
    reply = search(library, "executor timeout")
    assert reply.startswith("2 sections for 'executor timeout'")
    assert "[executor]" in reply and "[timeout]" in reply
    present = search(library, "executor timeout default")
    query = "executor timeout default missingterm"
    main_list = _untokened(present.replace("'executor timeout default'", repr(query)))
    for surface in ("cli", "mcp"):
        with replying(surface, "library_search"):
            assert (
                _untokened(search(library, query))
                == "No mirrored section holds 'missingterm'.\n" + main_list
            )
