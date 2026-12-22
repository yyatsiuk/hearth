"""`save` writes a copy of a read; `scrape` and `batch_scrape` only read."""

import csv
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from hearth.config import PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon import client
from hearth.engine.direct.client import DirectClient
from hearth.engine.router import Engine
from hearth.mcp import server as mcp_server
from hearth.models import ScrapeOptions
from hearth.output.render import render_document
from hearth.reading.continuation import paginating
from hearth.tools.caller import replying
from hearth.tools.reply import ReplyCall
from hearth.tools.requests import Health
from hearth.tools.sets import TOOL_SETS, ToolSet
from tests.support.engine_defaults import SchemeGate
from tests.support.fake_engine import page

_SITE = "http://127.0.0.1:8000/"
_GUIDE = "# Guide\n\nIntro.\n\n## Install\n\nRun the installer.\n\n## Usage\n\nCall it.\n"
_ROWS = "Item,Shelf\nApple,north\nPear,south\nPlum,north\n"
_FILES = {
    "guide.md": (_GUIDE, "text/markdown"),
    "notes.txt": ("Plain notes about shelves.\n", "text/plain"),
    "items.csv": (_ROWS, "text/csv"),
}


@pytest.fixture
async def reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[list[str]]:
    """The real daemon's tools over files served in process; yields the addresses fetched."""
    fetched: list[str] = []
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))

    def download(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        body, mime = _FILES[request.url.path.lstrip("/")]
        return httpx.Response(200, content=body.encode(), headers={"Content-Type": mime})

    gate = SchemeGate()
    engine = Engine(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(download))
    )
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: engine)
    app = daemon.create_app(settings, lambda: None)

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    def connect(self: client.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        )

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(client.ServiceClient, "__init__", connect)
    monkeypatch.chdir(tmp_path)
    async with app.router.lifespan_context(app):
        yield fetched


async def _call(tool: str, **arguments: Any) -> str:
    result = await mcp_server.server.call_tool(tool, arguments)
    assert isinstance(result, CallToolResult)
    return "\n".join(item.text for item in result.content if item.type == "text")


async def _refused(tool: str, **arguments: Any) -> str:
    with pytest.raises(ToolError) as refused:
        await mcp_server.server.call_tool(tool, arguments)
    return str(refused.value)


# The test configuration keeps its own files beside the project's.
_HARNESS = {"machine-policy.toml", "runtime", "home"}


def _written(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name not in _HARNESS)


async def test_save_writes_a_page(reads: list[str], tmp_path: Path) -> None:
    text = await _call("save", url=_SITE + "guide.md", path="notes/guide.md")

    saved = (tmp_path / "notes/guide.md").read_text(encoding="utf-8")
    assert saved.strip().endswith(_GUIDE.strip())  # After the file's front matter.
    assert "Saved: " in text and "Run the installer." not in text


async def test_save_writes_one_section(reads: list[str], tmp_path: Path) -> None:
    await _call("save", url=_SITE + "guide.md", path="install.md", section="Install")

    saved = (tmp_path / "install.md").read_text(encoding="utf-8")
    assert "Run the installer." in saved and "Call it." not in saved


async def test_save_writes_matching_rows_as_csv(reads: list[str], tmp_path: Path) -> None:
    await _call("save", url=_SITE + "items.csv", path="north.csv", query="Shelf north")

    rows = list(csv.reader((tmp_path / "north.csv").read_text(encoding="utf-8").splitlines()))
    assert rows == [["Item", "Shelf"], ["Apple", "north"], ["Plum", "north"]]


async def test_save_writes_several_pages_and_an_index(reads: list[str], tmp_path: Path) -> None:
    urls = [_SITE + "guide.md", _SITE + "notes.txt"]

    text = await _call("save", urls=urls, path="pages")

    names = _written(tmp_path / "pages")
    assert {"index.json", "index.md"} <= set(names) and len(names) == 4
    saved = "".join((tmp_path / "pages" / name).read_text(encoding="utf-8") for name in names)
    assert "Run the installer." in saved and "Plain notes about shelves." in saved
    assert text.count("Saved: ") == 2


@pytest.mark.parametrize(
    "arguments,rule",
    [
        ({"url": _SITE + "guide.md", "path": ".hidden/a.md"}, "hidden"),
        ({"url": _SITE + "guide.md", "path": "a.py"}, "extension"),
        ({"url": _SITE + "guide.md", "path": "/hearth-outside-roots/a.md"}, "allowed root"),
        ({"url": _SITE + "guide.md", "path": "taken.md"}, "cannot overwrite"),
        ({"urls": [_SITE + "guide.md"], "path": ".hidden"}, "hidden"),
        ({"urls": [_SITE + "guide.md"], "path": "/hearth-outside-roots"}, "allowed root"),
    ],
)
async def test_save_refuses_a_path_before_any_read(
    arguments: dict[str, Any], rule: str, reads: list[str], tmp_path: Path
) -> None:
    (tmp_path / "taken.md").write_text("User content", encoding="utf-8")

    text = await _call("save", **arguments)

    assert rule in text and "Allowed" in text
    assert reads == [] and _written(tmp_path) == ["taken.md"]
    assert (tmp_path / "taken.md").read_text(encoding="utf-8") == "User content"


@pytest.mark.parametrize(
    "arguments,words",
    [
        ({"path": "a.md"}, "url (one new file) or urls (a folder)"),
        ({"path": "a.md", "url": _SITE, "urls": [_SITE]}, "url (one new file) or urls"),
        ({"path": " ", "url": _SITE + "guide.md"}, "path"),
        ({"path": "d", "urls": [_SITE], "section": "Usage", "mode": "full"}, "section, mode"),
    ],
)
async def test_save_refuses_a_call_it_cannot_carry_out(
    arguments: dict[str, Any], words: str, reads: list[str], tmp_path: Path
) -> None:
    assert words in await _refused("save", **arguments)
    assert reads == [] and _written(tmp_path) == []


async def test_an_old_scrape_save_writes_nothing_and_names_the_call(
    reads: list[str], tmp_path: Path
) -> None:
    text = await _refused(
        "scrape",
        url=_SITE + "guide.md",
        save_to="notes.md",
        section="Install",
        fresh=True,
        images=True,
    )

    assert f'save(url="{_SITE}guide.md", path="notes.md", section="Install", fresh=true)' in text
    assert "images" in text
    assert reads == [] and _written(tmp_path) == []


async def test_an_old_batch_save_writes_nothing_and_names_the_call(
    reads: list[str], tmp_path: Path
) -> None:
    urls = [_SITE + "guide.md", _SITE + "notes.txt"]

    text = await _refused("batch_scrape", urls=urls, out_dir="pages", fallback=False)

    assert f'save(urls=["{urls[0]}", "{urls[1]}"], path="pages", fallback=false)' in text
    assert reads == [] and _written(tmp_path) == []


async def test_the_command_line_still_saves_through_scrape(
    reads: list[str], tmp_path: Path
) -> None:
    call = ReplyCall(
        cwd=str(tmp_path),
        source="cli",
        arguments={"url": _SITE + "guide.md", "save_to": "cli.md"},
    )

    reply = await client.ServiceClient().reply("scrape", call)

    assert not reply.tool_error and (tmp_path / "cli.md").is_file()


@pytest.mark.parametrize("tool_set", TOOL_SETS)
async def test_every_set_offers_save_and_scrape_no_longer_writes(
    tool_set: ToolSet, reads: list[str]
) -> None:
    mcp_server.server.use_tools(tool_set)
    try:
        tools = {t.name: t.input_schema for t in await mcp_server.server.list_tools()}
    finally:
        mcp_server.server.use_tools("all")

    assert set(tools["save"]["properties"]) == {
        "path",
        "url",
        "urls",
        "query",
        "section",
        "mode",
        "fresh",
        "fallback",
        "browser",
        "browser_http",
        "timeout_s",
        "first_page",
    }
    assert tools["save"]["required"] == ["path"]
    assert "save_to" not in tools["scrape"]["properties"]
    assert "out_dir" not in tools.get("batch_scrape", {}).get("properties", {})


def test_a_cut_read_names_a_save_that_keeps_its_reading_choices() -> None:
    document = page("https://docs.example/long.pdf", text="word " * 400)
    with (
        replying("mcp", "scrape"),
        paginating(document.url, ScrapeOptions(mode="full", first_page=21)),
    ):
        reply = render_document(document, 200)

    assert 'save(url, path="page.md", first_page=21, mode="full")' in reply
    assert "save_to" not in reply
