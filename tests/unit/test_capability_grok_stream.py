"""Grok's stream as the pinned Cursor agent writes it (shapes seen in the pilot, 2026-12-11).

Its init event names no MCP server, and an MCP call arrives as a generic `mcpToolCall`.
"""

import sys
from pathlib import Path

import pytest
from evals.capability import b3_finish
from evals.capability.b3_telemetry import grok_extra, grok_run
from evals.capability.commands import Pins
from evals.capability.grok_stream import listed_servers, ready_servers
from evals.capability.isolation import Session

PAGE = "https://pypi.example/pypi/tile/json"
PROMPT = f"Read {PAGE} and answer."
INIT = {
    "type": "system",
    "subtype": "init",
    "apiKeySource": "login",
    "cwd": "/tmp/work",
    "model": "Grok 4.7 256K Medium",
    "permissionMode": "default",
    "session_id": "s",
}


def hearth_call(tool: str, url: str, result: object) -> dict[str, object]:
    return {
        "type": "tool_call",
        "subtype": "completed",
        "tool_call": {
            "mcpToolCall": {
                "args": {
                    "name": tool,
                    "args": {"url": url},
                    "providerIdentifier": "hearth",
                    "serverIdentifier": "user-hearth",
                    "argumentsRepaired": False,
                    "refuseSavedSecrets": True,
                },
                "result": result,
            }
        },
    }


@pytest.mark.parametrize(
    ("listing", "ready"),
    [
        ("hearth: ready\n", ("hearth",)),
        ("\x1b[32mhearth\x1b[0m: ready\nother: error\n", ("hearth",)),
        ("No MCP servers configured\n", ()),
        ("", ()),
    ],
)
def test_the_cli_listing_names_the_ready_servers(listing: str, ready: tuple[str, ...]) -> None:
    assert ready_servers(listing) == ready


def test_listing_runs_the_cli_in_the_run_home(tmp_path: Path) -> None:
    fake = tmp_path / "agent.py"
    fake.write_text(
        "import os, sys\n"
        "assert sys.argv[1:] == ['mcp', 'list'] and os.environ['HOME'].endswith('home')\n"
        "print('hearth: ready')\n",
        encoding="utf-8",
    )
    cwd = tmp_path / "work"
    cwd.mkdir()
    session = Session(tmp_path, cwd, tmp_path / "home", {"HOME": str(tmp_path / "home")})
    assert listed_servers(session, [sys.executable, str(fake)]) == ("hearth",)
    broken = tmp_path / "broken.py"
    broken.write_text("raise SystemExit(3)\n", encoding="utf-8")
    assert listed_servers(session, [sys.executable, str(broken)]) == ()


def test_a_hearth_call_is_named_by_its_tool_and_grounds_the_answer() -> None:
    events = [
        INIT,
        hearth_call("scrape", PAGE, {"success": {"content": [{"text": "version 2"}]}}),
        hearth_call("unlock", PAGE, {"success": {"content": [{"text": "still waiting"}]}}),
        hearth_call("hearth-unlock", PAGE, {"success": {"content": [{"text": "waiting"}]}}),
        {"type": "result", "subtype": "success", "result": "2", "usage": {}},
    ]
    extra = grok_extra(events, approval="auto-review", prompt=PROMPT)
    assert [c["tool"] for c in extra["calls"]] == [
        "mcp__hearth__scrape",
        "mcp__hearth__unlock",
        "mcp__hearth__unlock",
    ]
    assert extra["grounded"] is True
    failed = [INIT, hearth_call("scrape", PAGE, {"error": "blocked"})]
    assert grok_extra(failed, approval="auto-review", prompt=PROMPT)["grounded"] is False


def test_the_listed_servers_reach_the_inventory_check() -> None:
    # The init event alone names none, which made every gk_hearth run a harness failure.
    events = [INIT, {"type": "result", "subtype": "success", "result": "2", "usage": {}}]
    assert grok_run(events)["catalog"]["servers"] == []
    unused = Path("/unused")
    item = b3_finish.Transcript(
        arm="gk_hearth",
        vendor="grok",
        events=events,
        malformed=False,
        raw="",
        stderr="",
        seconds=1.0,
        cap=False,
        code=0,
        path=unused,
        pins=Pins("m", "high", "img"),
        cwd=unused,
        prompt=PROMPT,
        trace=unused,
        home=unused,
        servers=("hearth",),
    )
    data = b3_finish._record(item)
    assert data["catalog"]["servers"] == ["hearth"]
