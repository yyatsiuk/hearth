import json
from pathlib import Path

from hearth.library.index import LibraryIndex
from hearth.library.layout import current, enforce_budget, include_for, mirrors, prune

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
    (directory / "mirror.json").write_text(json.dumps({"root": root, "refreshed_at": 1.0}))
    (directory / "index.json").write_text(json.dumps({"done": done}))
    (directory / "001-page.md").write_text("x" * size)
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
    (running / "index.json").write_text(json.dumps({"done": True}))
    assert [m.directory for m in prune(tmp_path)] == [old]
    assert [m.directory for m in current(tmp_path)] == [running] and not old.exists()


def test_budget_evicts_least_recently_used_mirrors_whole(tmp_path: Path) -> None:
    used = _generation(tmp_path, "https://docs.example/a/", "20260101-000000", done=True, size=600)
    idle = tmp_path / "docs" / "other.example" / "b--20260101-000000"
    idle.mkdir(parents=True)
    (idle / "mirror.json").write_text(json.dumps({"root": "https://other.example/b/"}))
    (idle / "001-page.md").write_text("y" * 600)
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
    page.write_text(PAGE)
    index = LibraryIndex(tmp_path)
    hits = index.search("TaskGroup cancels", [directory])
    assert hits and hits[0].heading == "Tasks > Task groups"
    lines = PAGE.splitlines()
    assert lines[hits[0].first - 1] == "## Task groups"
    assert "TaskGroup cancels" in "\n".join(lines[hits[0].first - 1 : hits[0].last])
    assert hits[0].url == "https://docs.example/guide/tasks"
    assert index.last_used() == {directory: index.last_used()[directory]}
    page.unlink()
    assert index.search("TaskGroup", [directory]) == []  # removed pages leave the index


def test_query_qualifier_alone_cannot_match_an_unrelated_section(tmp_path: Path) -> None:
    guide = tmp_path / "docs"
    guide.mkdir()
    (guide / "a.md").write_text("# Executors\n\nThe default worker runs tasks.")
    index = LibraryIndex(tmp_path)
    assert index.search("work_mem default", [guide]) == []
    assert index.search("default", [guide])
    (guide / "b.md").write_text("# Settings\n\nSet work_mem per session.")
    hits = index.search("work_mem default", [guide], limit=1)
    assert len(hits) == 1 and hits[0].heading == "Settings"
