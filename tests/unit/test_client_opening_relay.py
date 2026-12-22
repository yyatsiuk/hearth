"""The launcher around `hearth mcp` changes no byte, no error and no other command."""

import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from hearth.config import hearth_home
from hearth.tools.sets import TOOL_SETS
from tests.support.mcp_stdio import (
    CLI_ENTRY,
    ENTRY,
    Session,
    modern,
    record,
    store_file,
    stored_answers,
)

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps the CLI's own path"),
    pytest.mark.slow,
]

# The relay around a server that echoes each line, and sends a large one first for `big`.
_ECHO = """
import sys
from hearth.mcp.relay import relay
def serve():
    for line in sys.stdin.buffer:
        if line == b"big\\n":
            sys.stdout.buffer.write(b"x" * 5_000_000 + b"\\n")
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
relay(["mcp"], serve)
"""


def test_everything_else_passes_through_unchanged_and_in_order() -> None:
    sent = [
        b'{"jsonrpc": "2.0",  "id": 1, "method": "tools/call", "params": {}}\r\n',
        b"not json\n",
        b"\n",
        '{"note": "caf\u00e9 \u2603"}\n'.encode(),
        json.dumps({"id": 2, "result": "y" * 200_000}).encode() + b"\n",
        b"big\n",
        b'[{"jsonrpc":"2.0","id":3,"method":"ping"}]\n',
        b"no newline at the end",
    ]
    with Session(entry=_ECHO) as session:
        for line in sent:
            session.send(line)
        assert session.close() == 0, session.stderr()
        got = b"".join(session.lines.get() for _ in range(session.lines.qsize()))
    expected = b"".join(sent).replace(b"big\n", b"x" * 5_000_000 + b"\nbig\n")
    assert got == expected


def test_a_client_that_stops_reading_leaves_no_process() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", _ECHO],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write(b"one\n")
        process.stdin.flush()
        assert process.stdout.readline() == b"one\n"
        process.stdout.close()
        process.stdin.write(b"big\n")
        process.stdin.close()
        process.wait(timeout=10)
    finally:
        process.kill()


def test_a_server_that_stops_by_itself_ends_the_process() -> None:
    # A client that outlived an update answers and exits while its input is still open.
    stop = 'from hearth.mcp.relay import relay; relay(["mcp"], lambda: print("bye", flush=True))'
    with Session(entry=stop) as session:
        assert session.process.wait(timeout=10) == 0, session.stderr()
        assert session.line(5) == b"bye\n"


@pytest.mark.parametrize("stored", [False, True], ids=["first session", "stored opening"])
def test_a_server_that_fails_to_import_reports_what_it_does_today(stored: bool) -> None:
    broken = """
import importlib.abc, sys
class Broken(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "hearth.mcp.server":
            raise ImportError("synthetic broken install")
sys.meta_path.insert(0, Broken())
"""
    if stored:
        record(modern())
    outcomes = []
    for entry in (CLI_ENTRY, ENTRY):
        with Session(entry=broken + entry) as session:
            session.send(modern()[0])
            code = session.process.wait(timeout=30)
            outcomes.append((code, session.stderr().strip().splitlines()[-1]))
    assert outcomes[0] == outcomes[1] == (1, "ImportError: synthetic broken install")
    # A server that cannot start is not spoken for again.
    assert not store_file().exists()


def test_the_store_is_private_and_a_broken_one_only_costs_speed() -> None:
    first = record(modern())
    assert stat.S_IMODE(store_file().stat().st_mode) == 0o600
    assert not list(hearth_home().glob(".mcp-opening-*"))
    for broken in (b"{", b"[1]", b'{"files": 3, "answers": {}}', b"\xff" * 10):
        store_file().write_bytes(broken)
        with Session() as session:
            assert session.open(modern()) == first
            assert session.close() == 0, session.stderr()
        assert stored_answers(), broken
    for make in (lambda: os.mkfifo(store_file()), lambda: store_file().mkdir()):
        store_file().unlink()
        make()
        with Session() as session:
            assert session.open(modern()) == first
            assert session.close() == 0, session.stderr()
        if store_file().is_dir():
            break


def test_only_mcp_outside_windows_is_relayed(monkeypatch: pytest.MonkeyPatch) -> None:
    from hearth import launch  # noqa: PLC0415 - the module under test

    assert launch.relayed(["mcp"])
    for name in TOOL_SETS:
        assert launch.relayed(["mcp", "--tools", name])
    for args in ([], ["--version"], ["scrape", "mcp"], ["mcp", "--help"], ["mcpx"]):
        assert not launch.relayed(args), args
    monkeypatch.setattr(sys, "platform", "win32")
    assert not launch.relayed(["mcp"])


def test_other_commands_and_usage_errors_are_the_clis_own() -> None:
    for args in (("--version",), ("mcp", "--tools", "nonsense")):
        outcomes = []
        for entry in (CLI_ENTRY, ENTRY):
            with Session(entry=entry, args=args) as session:
                code = session.close()
                lines = [session.lines.get() for _ in range(session.lines.qsize())]
                outcomes.append((code, lines, session.stderr()))
        assert outcomes[0] == outcomes[1], args


def test_the_installed_command_is_the_launcher() -> None:
    project = tomllib.loads(
        (Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert project["project"]["scripts"]["hearth"] == "hearth.launch:main"


def test_the_store_lives_in_the_configured_home(tmp_path: Path) -> None:
    home = tmp_path / "elsewhere"
    with Session(env={"HEARTH_HOME": f"{home}/sub/.."}) as session:
        session.open(modern())
        assert session.close() == 0, session.stderr()
    assert (home / "mcp-opening.json").is_file()
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
