import json
import tomllib
from pathlib import Path

import pytest

from tests.support.platform import WINDOWS, needs_symlinks


def test_preview_and_confirmation_are_required_for_agent_file_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    codex = tmp_path / ".codex/config.toml"
    codex.parent.mkdir()
    codex.write_text('# keep this\n[mcp_servers.other]\ncommand = "other"\n', encoding="utf-8")
    claude = tmp_path / ".claude.json"
    claude.write_text(
        '{"mcpServers":{"hearth":{"command":"private-existing"}},"name":"existing"}',
        encoding="utf-8",
    )
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home with spaces"))

    lines: list[str] = []

    def decline(prompt: str) -> str:
        assert lines[-1] == str(codex)
        assert "mcp_servers.hearth" in "\n".join(lines)
        return ""

    before = codex.read_bytes()
    setup_agents.offer_registration(tmp_path, lines.append, decline)
    assert codex.read_bytes() == before
    setup_agents.offer_registration(tmp_path, lines.append, lambda _: "y")
    doc = tomllib.loads(codex.read_text(encoding="utf-8"))
    assert doc["mcp_servers"]["other"] == {"command": "other"}
    assert doc["mcp_servers"]["hearth"]["args"] == ["mcp"]
    assert doc["mcp_servers"]["hearth"]["env"]["HEARTH_HOME"] == str(tmp_path / "home with spaces")
    assert "# keep this" in codex.read_text(encoding="utf-8")
    assert "private-existing" not in "\n".join(lines)
    assert (
        json.loads(claude.read_text(encoding="utf-8"))["mcpServers"]["hearth"]["command"]
        == "private-existing"
    )
    described = setup_agents.registered_tool_sets(tmp_path, setup_agents.MCPSettings())
    assert described == [("Claude Code", "core"), ("Codex", "core")]
    # A person selects another set by adding the argument to the entry.
    codex.write_text(
        codex.read_text(encoding="utf-8").replace(
            'args = ["mcp"]', 'args = ["mcp", "--tools", "all"]'
        ),
        encoding="utf-8",
    )
    described = setup_agents.registered_tool_sets(tmp_path, setup_agents.MCPSettings())
    assert described == [("Claude Code", "core"), ("Codex", "all")]


def test_doctor_names_a_set_the_home_pins_only_when_it_is_not_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.config import Settings  # noqa: PLC0415
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.delenv("HEARTH_MCP__TOOLS", raising=False)
    assert setup_agents.pinned_set(Settings().mcp) is None
    config = tmp_path / "config.toml"
    config.write_text('[mcp]\ntools = "core"\n', encoding="utf-8")
    assert setup_agents.pinned_set(Settings().mcp) is None
    config.write_text('[mcp]\ntools = "all"\n', encoding="utf-8")
    assert setup_agents.pinned_set(Settings().mcp) == (
        f"[mcp] tools in {config} pins the all tool set; the default is core"
    )


def _three_agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    monkeypatch.delenv("HEARTH_HOME", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    files = {
        "Claude Code": tmp_path / ".claude.json",
        "Cursor": tmp_path / ".cursor/mcp.json",
        "Codex": tmp_path / ".codex/config.toml",
    }
    for path in files.values():
        path.parent.mkdir(exist_ok=True)
        path.touch()
    return files


def test_several_agents_are_one_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    files = _three_agents(tmp_path, monkeypatch)
    lines: list[str] = []
    asked: list[str] = []

    def answer(prompt: str) -> str:
        asked.append("\n".join(lines))
        return "y"

    setup_agents.offer_registration(tmp_path, lines.append, answer)
    assert len(asked) == 1
    # Who gets it, in which file and what is run are on screen before the question.
    assert all(name in asked[0] and str(path) in asked[0] for name, path in files.items())
    assert str(setup_agents.launcher()) in asked[0]
    assert all("hearth" in path.read_text(encoding="utf-8") for path in files.values())


def test_a_person_can_still_choose_agent_by_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    files = _three_agents(tmp_path, monkeypatch)
    lines: list[str] = []
    answers = iter(["c", "", "y", "n"])
    setup_agents.offer_registration(tmp_path, lines.append, lambda _: next(answers))
    written = [name for name, path in files.items() if path.read_text(encoding="utf-8")]
    assert written == ["Cursor"]
    assert '"mcpServers"' in "\n".join(lines)  # The exact entry is shown on this way.


@pytest.mark.parametrize("answer", ["", "n", "what"])
def test_no_agent_file_is_touched_without_a_yes(
    answer: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    files = _three_agents(tmp_path, monkeypatch)
    setup_agents.offer_registration(tmp_path, lambda _: None, lambda _: answer)
    assert not any(path.read_text(encoding="utf-8") for path in files.values())


def _symlinked_home(tmp_path: Path) -> Path:
    real = tmp_path / "real-parent"
    (real / "hearth").mkdir(parents=True)
    alias = tmp_path / "linked-parent"
    alias.symlink_to(real, target_is_directory=True)
    return alias / "hearth"


@needs_symlinks
def test_agent_entries_keep_the_symlinked_home_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    home = _symlinked_home(tmp_path)
    monkeypatch.setenv("HEARTH_HOME", str(home))
    for name in ("Claude Code", "Codex"):
        entry = setup_agents._entry(setup_agents.Agent(name, tmp_path / "unused"))
        assert entry["env"] == {"HEARTH_HOME": str(home)}


def test_antigravity_is_offered_an_entry_that_shows_the_page_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    config = tmp_path / ".gemini/config/mcp_config.json"
    config.parent.mkdir(parents=True)
    # Antigravity creates this file empty.
    config.touch()

    setup_agents.offer_registration(tmp_path, lambda _: None, lambda _: "y")

    entry = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["hearth"]
    assert entry["args"] == ["mcp"]
    # It tells the model only the names of other tools, so scrape has to be loaded up front.
    assert entry["tools"] == {"scrape": {"eager": True}}
    described = setup_agents.registered_tool_sets(tmp_path, setup_agents.MCPSettings())
    assert described == [("Antigravity", "core")]


@pytest.mark.parametrize("known", [False, True])
def test_setup_gives_any_other_agent_the_command_to_run(
    known: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    monkeypatch.delenv("HEARTH_HOME", raising=False)
    monkeypatch.setattr("sys.argv", ["/a person/bin/hearth"])
    if known:
        cursor = tmp_path / ".cursor/mcp.json"
        cursor.parent.mkdir()
        cursor.write_text("{}", encoding="utf-8")
    lines: list[str] = []
    setup_agents.offer_registration(tmp_path, lines.append, lambda _: "")
    quote = '"' if WINDOWS else "'"  # PowerShell and a POSIX shell
    program = Path("/a person/bin/hearth").absolute()  # with a drive on Windows
    assert lines[-1] == f"{quote}{program}{quote} mcp"
    assert "any other agent" in lines[-2].lower()
