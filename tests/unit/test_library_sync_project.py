"""library_sync plans from the folder the agent names, and always says which folder."""

from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.daemon import library_tools
from hearth.library.lockfiles import Dependency
from hearth.library.sync import Plan, render_plan
from tests.support.reply_service import installed_replies


def _text(result: object) -> str:
    assert isinstance(result, CallToolResult) and not result.is_error
    return "\n".join(item.text for item in result.content if item.type == "text")


def test_plan_names_the_folder_and_explains_an_empty_one(tmp_path: Path) -> None:
    empty = render_plan([], tmp_path)
    assert str(tmp_path) in empty and "uv.lock" in empty and "project" in empty
    dependency = Dependency("pypi", "httpx", "0.28.1")
    one = render_plan([Plan(dependency, (("https://www.python-httpx.org/", False),))], tmp_path)
    assert one.startswith(f"1 direct dependencies in {tmp_path}:")


async def test_mcp_sync_reads_the_named_project_not_the_server_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "service"
    project.mkdir()
    seen: list[Path] = []

    async def plan(folder: Path, settings: object) -> list[Plan]:
        seen.append(folder)
        return []

    monkeypatch.setattr(library_tools, "plan_sync", plan)
    installed_replies(monkeypatch)
    monkeypatch.chdir(tmp_path)
    named = {"dry_run": True, "project": str(project)}
    text = _text(await mcp_server.server.call_tool("library_sync", named))
    assert seen == [project] and str(project) in text
    text = _text(await mcp_server.server.call_tool("library_sync", {"dry_run": True}))
    assert seen[-1] == tmp_path and str(tmp_path) in text


async def test_mcp_sync_refuses_a_folder_that_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def plan(folder: Path, settings: object) -> list[Plan]:
        raise AssertionError("planned from a missing folder")

    monkeypatch.setattr(library_tools, "plan_sync", plan)
    installed_replies(monkeypatch)
    result = await mcp_server.server.call_tool(
        "library_sync", {"dry_run": True, "project": str(tmp_path / "missing")}
    )
    assert "not a folder" in _text(result)
