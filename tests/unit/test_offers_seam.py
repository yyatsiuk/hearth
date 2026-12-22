"""The core runs whole without the priced-offer kinds, and unchanged with them (registry.py)."""

import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from hearth import registry
from hearth.daemon.documents import for_caller
from hearth.daemon.scrape_call import Reads
from hearth.daemon.tool_support import ToolCall, current
from hearth.engine.extract.posting.board_line import WARNING, board_line
from hearth.models import Diagnostics, Document
from hearth.tools.reply import ReplyCall
from hearth.tools.sets import ToolSet
from tests.support.platform import ABSOLUTE_CWD

ROOT = Path(__file__).resolve().parents[2]
URL = "https://job-boards.greenhouse.io/acme"
ROWS = "\n".join(f"| [Engineer {n}]({URL}/jobs/{5000 + n}) |" for n in range(3))
BOARD = f"# Open Roles\n\n## 512 jobs\n\n| Job |\n| --- |\n{ROWS}"
COUNTED = "This board lists 512 jobs and the text read holds 3 of them."
COMMAND = '`hearth offers job "<role>" --employer acme`'

# Everything a caller sees, observed in a process whose imports refuse every offer module.
_ABSENT = f"""
import tests.support.without_offers  # noqa: F401 - first, before any hearth import
import asyncio, json, sys
from datetime import UTC, datetime

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

import hearth.daemon.app  # noqa: F401
from hearth import cli
from hearth.setup import doctor
from hearth.mcp import server as mcp_server
from hearth import registry
from hearth.daemon.one_shot import reply_once
from hearth.daemon.documents import for_caller
from hearth.tools.reply import ReplyCall
from hearth.daemon.tool_registry import catalog
from hearth.engine.extract.posting.board_line import WARNING, board_line
from hearth.models import Diagnostics, Document
from tests.support.cli_help import help_text
from tests.support.reply_service import installed_replies

installed_replies(pytest.MonkeyPatch())
runner = CliRunner()


async def offers_calls():
    seen = {{}}
    for tool_set in ("all", "core"):
        mcp_server.server.use_tools(tool_set)
        try:
            await mcp_server.server.call_tool("offers", {{"kind": "flight"}})
        except ToolError as error:
            seen[tool_set] = str(error)
    call = ReplyCall(cwd={ABSOLUTE_CWD!r}, arguments={{}}, source="cli")
    reply = await reply_once("offers", call)
    seen["cli"] = [reply.tool_error, reply.text]
    return seen


board = board_line({URL!r}, {BOARD!r})
document = Document(
    url={URL!r},
    final_url={URL!r},
    status="ok",
    markdown=board + "\\n\\n" + {BOARD!r},
    fetched_at=datetime.now(UTC),
    diagnostics=Diagnostics(warnings=(WARNING,)),
)
command = runner.invoke(cli.app, ["offers", "job", "--help"])
print(json.dumps({{
    "present": registry.present(),
    "all": [tool["name"] for tool in catalog("all").tools],
    "help": runner.invoke(cli.app, ["--help"]).output,
    "mcp_help": help_text(cli.app, "mcp"),
    "offers_command": [command.exit_code, command.output],
    "calls": asyncio.run(offers_calls()),
    "board": for_caller(document).markdown.split("\\n")[0],
    "doctor": doctor.render_doctor(
        doctor.DoctorReport(checks=(doctor._offer_check(),), exit_code=0), compact=True
    ),
}}))
"""


@pytest.fixture(scope="module")
def absent() -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-c", _ABSENT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    return cast(dict[str, Any], json.loads(done.stdout.strip().splitlines()[-1]))


@pytest.mark.slow
def test_without_the_offer_kinds_all_lists_the_sixteen_core_tools(absent: dict[str, Any]) -> None:
    assert absent["present"] is False
    assert len(absent["all"]) == 16
    assert {"offers", "availability", "cars"}.isdisjoint(absent["all"])


def test_without_the_offer_kinds_the_command_line_has_no_offers(absent: dict[str, Any]) -> None:
    assert "offers" not in absent["help"]
    code, output = absent["offers_command"]
    assert code == 2 and "No such command 'offers'" in output
    assert "--tools" in absent["mcp_help"] and "offers" not in absent["mcp_help"]


def test_without_the_offer_kinds_an_offers_call_gets_one_sentence(absent: dict[str, Any]) -> None:
    sentence = registry.NOT_INSTALLED
    assert absent["calls"] == {"all": sentence, "core": sentence, "cli": [True, sentence]}


def test_without_the_offer_kinds_a_board_line_and_doctor_say_so(absent: dict[str, Any]) -> None:
    assert absent["board"] == COUNTED
    assert (
        absent["doctor"]
        == "Priced-offer kinds not installed: no offers tool or hearth offers command."
    )


@pytest.fixture
def fresh_registry() -> Iterator[None]:
    registry.loaded.cache_clear()
    yield
    registry.loaded.cache_clear()


@pytest.mark.parametrize(
    "missing",
    [
        "hearth.offers",
        "hearth.offers.cars",
        "hearth.offers.cli_offers",
        "hearth.offers.tool",
    ],
)
def test_a_missing_offer_module_means_the_offer_kinds_are_absent(
    monkeypatch: pytest.MonkeyPatch, fresh_registry: None, missing: str
) -> None:
    def refuse(name: str) -> object:
        raise ModuleNotFoundError(f"No module named {missing!r}", name=missing)

    monkeypatch.setattr(registry, "importlib", SimpleNamespace(import_module=refuse))
    assert registry.loaded() == registry.EMPTY


@pytest.mark.parametrize(
    "error",
    [
        ModuleNotFoundError("No module named 'lxml'", name="lxml"),
        ModuleNotFoundError("No module named 'hearth.engine.gone'", name="hearth.engine.gone"),
        # A typo inside an offer package that is installed is a bug, not an absent package.
        ModuleNotFoundError(
            "No module named 'hearth.offers.cars.contract'", name="hearth.offers.cars.contract"
        ),
        ImportError("cannot import name 'Kind' from 'hearth.offers.cars.contracts'"),
        ValueError("a bug in the offer code"),
    ],
)
def test_any_other_error_in_the_offer_code_propagates(
    monkeypatch: pytest.MonkeyPatch, fresh_registry: None, error: Exception
) -> None:
    def register() -> registry.Registry:
        raise error

    module = SimpleNamespace(register=register)
    monkeypatch.setattr(registry, "importlib", SimpleNamespace(import_module=lambda name: module))
    with pytest.raises(type(error)):
        registry.loaded()


def _board_for(source: str, tool_set: ToolSet) -> str:
    document = Document(
        url=URL,
        final_url=URL,
        status="ok",
        markdown=f"{board_line(URL, BOARD)}\n\n{BOARD}",
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(warnings=(WARNING,)),
    )
    body = ReplyCall(cwd=ABSOLUTE_CWD, arguments={}, source=source, tool_set=tool_set)  # type: ignore[arg-type]
    token = current.set(ToolCall(body, cast(Request, None), cast(Reads, None)))
    try:
        return for_caller(document).markdown.split("\n")[0]
    finally:
        current.reset(token)


def test_a_board_line_names_the_offers_tool_only_for_a_session_that_lists_it() -> None:
    tool = f"{COUNTED} `offers` with kind `job` and employer `acme` reads the whole board."
    assert _board_for("mcp", "all") == tool
    for tool_set in ("core", "small", "research"):
        assert _board_for("mcp", tool_set) == COUNTED
    assert _board_for("cli", "all") == f"{COUNTED} {COMMAND} reads the whole board."
