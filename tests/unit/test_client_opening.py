"""`hearth mcp` answers a session's opening from a store, only with what its server would say."""

import json
import os
import shutil
import signal
import sys
from pathlib import Path

import pytest

from hearth.config import hearth_home
from tests.support.mcp_stdio import (
    META,
    Session,
    legacy,
    modern,
    record,
    request,
    store_file,
    stored_answers,
)

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps the CLI's own path"),
    pytest.mark.slow,
]


@pytest.mark.parametrize("opening", [modern(), legacy()], ids=["discover", "initialize"])
def test_a_second_session_is_answered_while_the_server_import_is_held(
    opening: list[dict[str, object]],
) -> None:
    first = record(opening)
    stored = store_file().read_bytes()
    with Session(held=True) as session:
        assert session.open(opening) == first
        # Sent before the import is done: it waits for the server and reaches it in order.
        session.send(request(9, "prompts/get", name="absent", _meta=META))
        assert session.line(0.3) is None
        session.release()
        line = session.line()
        assert line is not None and json.loads(line)["id"] == 9, session.stderr()
        # The server's own replies to the stored requests are not sent a second time.
        assert session.line(1) is None
        assert session.close() == 0, session.stderr()
    assert store_file().read_bytes() == stored


def test_a_client_that_leaves_before_the_server_answers_keeps_the_store() -> None:
    record(modern())
    stored = store_file().read_bytes()
    with Session(held=True) as session:
        session.open(modern())
        session.wait_until_held()
        # The server starts with its input already ended and fails what it has not answered.
        assert session.close() == 0, session.stderr()
        later = [session.lines.get() for _ in range(session.lines.qsize())]
    assert not any(b"list_changed" in line for line in later), later
    assert store_file().read_bytes() == stored


def test_a_stored_answer_takes_the_new_requests_id() -> None:
    first = record(modern())
    with Session(held=True) as session:
        replies = session.open(modern(first_id=40))
        assert session.close() == 0
    renumbered = [
        line.replace(b'"id":%d,' % old, b'"id":%d,' % (old + 40), 1)
        for old, line in zip((0, None, 1, 2, 3), first, strict=True)
        if old is not None
    ]
    assert [replies[0], *replies[2:]] == renumbered
    assert replies[1] == first[1]


def test_interrupt_after_the_list_leaves_at_once() -> None:
    record(modern())
    with Session() as session:
        session.open(modern())
        # A reply only the server can give: it is serving now, not still importing.
        session.ask(request(9, "prompts/get", name="absent", _meta=META))
        session.process.send_signal(signal.SIGINT)
        # The default action of the signal: no handler, nothing to wait for.
        assert session.process.wait(timeout=0.5) == -signal.SIGINT


def test_end_of_input_and_termination_still_leave() -> None:
    record(modern())
    with Session() as session:
        session.open(modern())
        session.process.terminate()
        assert session.process.wait(timeout=5) == -signal.SIGTERM
    with Session() as session:
        session.open(modern())
        assert session.close() == 0, session.stderr()
    # A client that leaves before the server is imported.
    with Session() as session:
        for message in modern():
            session.send(message)
        assert session.close() == 0, session.stderr()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "change", ["config", "environment", "tool set", "request", "machine policy"]
)
def test_a_stored_answer_is_not_used_after_a_change(change: str) -> None:
    record(modern())
    args: tuple[str, ...] = ("mcp",)
    env: dict[str, str] = {}
    opening = modern()
    if change == "config":
        _write(hearth_home() / "config.toml", "[output]\ndefault_max_chars = 17321\n")
    elif change == "environment":
        env = {"HEARTH_OUTPUT__DEFAULT_MAX_CHARS": "17321"}
    elif change == "tool set":
        args = ("mcp", "--tools", "small")
    elif change == "request":
        opening = modern(meta={**META, "io.modelcontextprotocol/clientInfo": {"name": "other"}})
    else:
        _write(Path(os.environ["HEARTH_POLICY_FILE"]), "# edited\n")
    _assert_not_served(args, env, opening)


def _assert_not_served(
    args: tuple[str, ...], env: dict[str, str], opening: list[dict[str, object]]
) -> None:
    with Session(args=args, env=env, held=True) as session:
        session.wait_until_held()
        session.send(opening[0])
        assert session.line(0.7) is None, "a stored answer was used"
        session.release()
        assert session.line() is not None, session.stderr()
        assert session.close() == 0, session.stderr()


def _checkout(folder: Path) -> tuple[Path, dict[str, str]]:
    """A copy of the package that a test may change, and the environment that runs it."""
    package = folder / "src" / "hearth"
    source = Path(__file__).parents[2] / "src" / "hearth"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__"))
    return package, {"PYTHONPATH": str(package.parent)}


@pytest.mark.parametrize("change", ["module", "declarations", "pull", "pull in a worktree"])
def test_a_stored_answer_is_not_used_after_the_code_changes(change: str, tmp_path: Path) -> None:
    # An update of an editable install rewrites sources and moves the checkout's HEAD.
    package, env = _checkout(tmp_path)
    log = tmp_path / ".git" / "logs" / "HEAD"
    if change == "pull in a worktree":
        _write(tmp_path / ".git", "gitdir: linked\n")
        log = tmp_path / "linked" / "logs" / "HEAD"
    _write(log, "clone\n")
    record(modern(), env=env)
    with Session(env=env, held=True) as session:  # unchanged, the copy is answered from the store
        session.open(modern()[:1])
        assert session.close() == 0
    edited = {"module": package / "tools" / "sets.py", "declarations": package / "mcp/catalog.json"}
    with edited.get(change, log).open("a", encoding="utf-8") as stream:
        stream.write("\n")
    _assert_not_served(("mcp",), env, modern())


def test_nothing_is_stored_when_the_code_changes_under_a_starting_server(tmp_path: Path) -> None:
    package, env = _checkout(tmp_path)
    with Session(env=env, held=True) as session:
        session.wait_until_held()
        with (package / "tools" / "sets.py").open("a", encoding="utf-8") as stream:
            stream.write("\n")
        session.release()
        session.open(modern())
        assert session.close() == 0, session.stderr()
    assert not stored_answers()


@pytest.mark.parametrize("opening", [modern(), legacy()], ids=["discover", "initialize"])
def test_a_stored_list_that_differs_is_replaced_and_announced(
    opening: list[dict[str, object]],
) -> None:
    first = record(opening)
    store = json.loads(store_file().read_bytes())
    store["answers"] = {
        key: text.replace('"tools":[', '"tools":[{"name":"gone","inputSchema":{}},')
        for key, text in store["answers"].items()
    }
    store_file().write_text(json.dumps(store), encoding="utf-8")
    with Session() as session:
        replies = session.open(opening)
        listed = 2 if "subscriptions/listen" in json.dumps(opening) else 1
        assert b'"gone"' in replies[listed], "the store was not used"
        note = session.line()
        assert note is not None, session.stderr()
        params = {"_meta": {"io.modelcontextprotocol/subscriptionId": "listen:0"}}
        expected = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
        if listed == 2:
            expected["params"] = params
        assert json.loads(note) == expected
        again = request(30, "tools/list", **({"_meta": META} if listed == 2 else {}))
        assert b'"gone"' not in session.ask(again)
        assert session.close() == 0, session.stderr()
    with Session(held=True) as session:
        assert session.open(opening) == first
        assert session.close() == 0


# A daemon that is up supplies the list, and it can be from another build or configuration.
_OTHER_DAEMON = """
from hearth.daemon import client
from hearth.mcp import server
from hearth.tools.catalog import finish_catalog
async def other(tool_set):
    tools = [dict(tool) for tool in server.packaged_catalog(tool_set).tools]
    tools[0]["description"] = "from another daemon"
    return finish_catalog(tuple(server.Tool.model_validate(tool) for tool in tools))
client.catalog_once = other
server.paths().socket.parent.mkdir(parents=True, exist_ok=True)
server.paths().socket.touch()
"""


def test_a_running_daemons_different_list_is_never_stored() -> None:
    record(modern())
    store_file().unlink()
    with Session(entry=_OTHER_DAEMON + "from hearth.launch import main; main()") as session:
        replies = session.open(modern())
        assert b"from another daemon" in replies[2]
        assert session.close() == 0, session.stderr()
    answers = stored_answers()
    assert answers and not any("from another daemon" in text for text in answers.values())
    assert not any('"tools":[' in text for text in answers.values())
