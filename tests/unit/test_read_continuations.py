"""Run the command or argument object exactly as the installed reader prints it."""

import asyncio
import json
import re
import shlex
from typing import Any

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.reading.focus import current_focus
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies
from tests.unit.test_pdf_partial_output import partial
from tests.unit.test_sdmx_rows import _SERIES

URL = "https://example.org/report?edition=1&format=text"


async def invoke(step: str) -> str:
    if step.startswith("hearth "):
        result = await asyncio.to_thread(CliRunner().invoke, app, shlex.split(step)[1:])
        assert result.exit_code == 0, result.output
        return result.output
    tool, args = step.split(" ", 1)
    result = await mcp_server.server.call_tool(tool, json.loads(args))
    assert result.content[0].type == "text"
    return result.content[0].text


def next_step(reply: str, label: str = "Next") -> str:
    return next(
        line.removeprefix(label + ": ")
        for line in reply.splitlines()
        if line.startswith(label + ": ")
    )


@pytest.mark.parametrize("source", ["cli", "mcp"])
async def test_character_continuation_stays_in_the_section_and_window(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    async def scrape(request: ScrapeRequest) -> Document:
        assert request.options.first_page == 301 and request.options.mode == "full"
        assert request.options.screenshots
        return page(
            URL,
            text="# Start\n\n" + "other " * 50 + "\n\n# Quote's end\n\nFirst.\n\nSecond.\n\nThird.",
        )

    installed_replies(monkeypatch, scrape=scrape)
    args = {
        "url": URL,
        "section": "Quote's end",
        "max_chars": 23,
        "first_page": 301,
        "mode": "full",
        "fallback": False,
        "screenshots": True,
    }
    cli = [
        "hearth",
        "scrape",
        URL,
        "--section",
        "Quote's end",
        "--max-chars",
        "23",
        "--first-page",
        "301",
        "--full",
        "--no-fallback",
        "--screenshots",
    ]
    first = await invoke(shlex.join(cli) if source == "cli" else "scrape " + json.dumps(args))
    assert "First." in first and "Second." not in first
    later = await invoke(next_step(first))
    assert "Section 2" in later and "Second." in later and "other" not in later


@pytest.mark.parametrize("source", ["cli", "mcp"])
@pytest.mark.parametrize("tool", ["scrape", "outline"])
async def test_pdf_continuation_starts_the_next_window(
    monkeypatch: pytest.MonkeyPatch, source: str, tool: str
) -> None:
    pages: list[int] = []

    async def scrape(request: ScrapeRequest) -> Document:
        pages.append(request.options.first_page)
        assert request.options.timeout_s == 90
        if tool == "scrape":
            focus = current_focus.get()
            assert focus and focus.query == "query's text"
            assert request.options.fallback is False
        return partial(first=pages[-1], last=min(600, pages[-1] + 299), total=600)

    installed_replies(monkeypatch, scrape=scrape)
    args: dict[str, Any] = {"url": URL, "timeout_s": 90}
    cli = ["hearth", tool, URL, "--timeout", "90"]
    if tool == "scrape":
        args.update(query="query's text", fallback=False)
        cli.extend(["--query", "query's text", "--no-fallback"])
    first = await invoke(shlex.join(cli) if source == "cli" else tool + " " + json.dumps(args))
    second = await invoke(next_step(first, "Next pages"))
    assert pages == [1, 301]
    assert "Next pages:" not in second
    assert ("Showing all the text read" if tool == "scrape" else "Outline:") in second


@pytest.mark.parametrize("source", ["cli", "mcp"])
@pytest.mark.parametrize("kind", ["json", "xml", "sdmx"])
async def test_record_and_observation_offsets_continue_at_the_next_row(
    monkeypatch: pytest.MonkeyPatch, source: str, kind: str
) -> None:
    body = {
        "json": json.dumps({"items": [{"name": f"item-{n}"} for n in range(80)]}),
        "xml": "<feed>"
        + "".join(f"<entry><name>item-{n}</name></entry>" for n in range(80))
        + "</feed>",
        "sdmx": json.dumps(_SERIES),
    }[kind]

    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text=body).model_copy(
            update={"content_type": "xml" if kind == "xml" else "json"}
        )

    installed_replies(monkeypatch, scrape=scrape)
    limit = 360
    first = await invoke(
        shlex.join(["hearth", "scrape", URL, "--no-fallback", "--max-chars", str(limit)])
        if source == "cli"
        else "scrape " + json.dumps({"url": URL, "max_chars": limit})
    )
    step = next_step(first, "Next rows" if kind == "sdmx" else "Next records")
    following = await invoke(step)
    if kind == "sdmx":
        last = int(re.search(r"Rows 1-(\d+) of", first)[1])
        assert f"Rows {last + 1}-" in following
    else:
        shown = [int(n) for n in re.findall(r"^\[(\d+)\]", first, re.M)]
        assert shown and f"[{shown[-1] + 1}] name: item-{shown[-1] + 1}" in following


@pytest.mark.parametrize("source", ["cli", "mcp"])
@pytest.mark.parametrize("kind", ["json", "xml"])
async def test_tiny_record_pages_show_each_value_before_advancing(
    monkeypatch: pytest.MonkeyPatch, source: str, kind: str
) -> None:
    names = ["alpha", "beta", "gamma"]
    body = (
        json.dumps({"items": [{"name": name} for name in names]})
        if kind == "json"
        else "<feed>" + "".join(f"<entry><name>{name}</name></entry>" for name in names) + "</feed>"
    )

    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text=body).model_copy(update={"content_type": kind})

    installed_replies(monkeypatch, scrape=scrape)
    step = (
        shlex.join(["hearth", "scrape", URL, "--max-chars", "35"])
        if source == "cli"
        else "scrape " + json.dumps({"url": URL, "max_chars": 35})
    )
    seen: list[tuple[str, str]] = []
    for _ in names:
        reply = await invoke(step)
        rows = re.findall(r"^\[(\d+)\] name: (\w+)$", reply, re.M)
        assert rows
        seen.extend(rows)
        if "Next records:" not in reply:
            break
        step = next_step(reply, "Next records")
    assert seen == [(str(i), name) for i, name in enumerate(names)]
    assert "Next records:" not in reply


async def test_unreadable_record_budget_retries_the_same_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text='[{"count":12},{"count":34}]').model_copy(
            update={"content_type": "json"}
        )

    installed_replies(monkeypatch, scrape=scrape)
    first = await invoke("scrape " + json.dumps({"url": URL, "max_chars": 1, "offset": 1}))
    again = await invoke(next_step(first, "Next records"))
    assert "[1] count: 34" in again and "Next records:" not in again
