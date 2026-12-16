"""The Windows form of setup, run on any system by naming the platform."""

import errno
import json
import socket
import sys
import tomllib
from pathlib import Path

import pytest

from hearth.setup import agents as setup_agents
from hearth.setup import files as setup_files
from hearth.setup import shell
from hearth.setup.config import ConfigFile

WINDOWS_PROGRAM = r"C:\Users\A B\.local\bin\hearth.exe"
WINDOWS_HOME = r"C:\Users\A B\hearth home"


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")


def test_a_command_line_is_written_for_the_terminal_of_this_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = ["claude", "mcp", "add", "--scope", "user", "hearth", "--", WINDOWS_PROGRAM, "mcp"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert shell.command_line(args).count("'") == 2
    monkeypatch.setattr(sys, "platform", "win32")
    assert shell.command_line(args) == (
        r'claude mcp add --scope user hearth "--" "C:\Users\A B\.local\bin\hearth.exe" mcp'
    )
    assert shell.command_line([WINDOWS_PROGRAM, "mcp"]) == (
        r'& "C:\Users\A B\.local\bin\hearth.exe" mcp'
    )
    assert shell.command_line([r"C:\tools\hearth.exe", "mcp"]) == r"C:\tools\hearth.exe mcp"
    assert shell.command_line(["--env", rf"HEARTH_HOME={WINDOWS_HOME}"]) == (
        rf'--env "HEARTH_HOME={WINDOWS_HOME}"'
    )


@pytest.mark.parametrize(
    ("argument", "written"),
    [
        ("", '""'),
        ("a$b", '"a`$b"'),
        ('say "hi"', '"say `"hi`""'),
        ("tick`s", '"tick``s"'),
        ("O'Brien", '"O\'Brien"'),
        ("a;b", '"a;b"'),
    ],
)
def test_powershell_characters_that_act_inside_a_word_are_escaped(
    windows: None, argument: str, written: str
) -> None:
    assert shell.command_line(["tool", argument]) == f"tool {written}"


def test_the_launcher_is_the_real_exe_when_argv_leaves_the_suffix_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "hearth.exe"
    program.touch()
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "hearth")])
    monkeypatch.setattr(sys, "platform", "darwin")
    assert setup_agents.launcher() == tmp_path / "hearth"
    monkeypatch.setattr(sys, "platform", "win32")
    assert setup_agents.launcher() == program
    monkeypatch.setattr(sys, "argv", [str(program)])
    assert setup_agents.launcher() == program
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "other")])
    assert setup_agents.launcher() == tmp_path / "other"


def test_registrations_keep_the_backslashes_of_windows_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    monkeypatch.setattr(setup_agents, "launcher", lambda: Path(WINDOWS_PROGRAM))
    monkeypatch.setattr(setup_agents, "hearth_home", lambda: Path(WINDOWS_HOME))
    monkeypatch.setenv("HEARTH_HOME", WINDOWS_HOME)
    codex = tmp_path / ".codex/config.toml"
    codex.parent.mkdir()
    codex.write_text("[mcp_servers.other]\ncommand = 'other'\n", encoding="utf-8")
    claude = tmp_path / ".claude.json"
    claude.write_text("{}", encoding="utf-8")

    setup_agents.offer_registration(tmp_path, lambda _: None, lambda _: "y")

    entry = tomllib.loads(codex.read_text(encoding="utf-8"))["mcp_servers"]["hearth"]
    assert entry["command"] == WINDOWS_PROGRAM
    assert entry["env"] == {"HEARTH_HOME": WINDOWS_HOME}
    entry = json.loads(claude.read_text(encoding="utf-8"))["mcpServers"]["hearth"]
    assert entry["command"] == WINDOWS_PROGRAM
    assert entry["env"] == {"HEARTH_HOME": WINDOWS_HOME}


def test_other_agents_get_the_program_and_the_variable_on_separate_lines(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_agents, "launcher", lambda: Path(WINDOWS_PROGRAM))
    monkeypatch.setattr(setup_agents, "hearth_home", lambda: Path(WINDOWS_HOME))
    monkeypatch.setenv("HEARTH_HOME", WINDOWS_HOME)
    lines: list[str] = []
    setup_agents.describe_other_agents(lines.append)
    assert lines[1] == r'"C:\Users\A B\.local\bin\hearth.exe" mcp'
    assert WINDOWS_HOME in lines[2] and "HEARTH_HOME" in lines[2]
    assert not any("env " in line for line in lines)
    monkeypatch.delenv("HEARTH_HOME")
    lines.clear()
    setup_agents.describe_other_agents(lines.append)
    assert len(lines) == 2


def test_claude_desktop_is_found_by_its_folder_in_either_windows_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roaming, local = tmp_path / "Roaming", tmp_path / "Local"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(sys, "platform", "win32")

    def desktop() -> list[setup_agents.Agent]:
        return [a for a in setup_agents._clients(tmp_path) if a.name == "Claude Desktop"]

    standard = roaming / "Claude/claude_desktop_config.json"
    assert [a.path for a in desktop()] == [standard]
    assert not desktop()[0].detected
    (roaming / "Claude").mkdir(parents=True)
    assert desktop()[0].detected
    packaged = local / "Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude"
    packaged.mkdir(parents=True)
    found = desktop()
    assert [a.path for a in found] == [packaged / "claude_desktop_config.json", standard]
    assert all(a.detected for a in found)


def test_other_agents_keep_their_paths_under_the_user_folder_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    paths = {a.name: a.path for a in setup_agents._clients(tmp_path)}
    assert paths["Claude Code"] == tmp_path / ".claude.json"
    assert paths["Cursor"] == tmp_path / ".cursor/mcp.json"
    assert paths["Codex"] == tmp_path / ".codex/config.toml"
    assert paths["Antigravity"] == tmp_path / ".gemini/config/mcp_config.json"


@pytest.mark.parametrize("mode", ["bom", "crlf", "both", "plain"])
def test_an_edited_file_keeps_its_byte_order_mark_and_line_endings(
    tmp_path: Path, mode: str
) -> None:
    text = '# keep this\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
    if mode in {"plain", "bom"}:
        text = text.replace("\r\n", "\n")
    original = text.encode()
    if mode in {"bom", "both"}:
        original = b"\xef\xbb\xbf" + original
    path = tmp_path / "config.toml"
    path.write_bytes(original)
    config = ConfigFile.read(path)
    doc = config.toml()
    doc["mcp_servers"]["hearth"] = {"command": WINDOWS_PROGRAM}  # type: ignore[index]
    config.write(doc.as_string().encode())

    written = path.read_bytes()
    assert written.startswith(b"\xef\xbb\xbf") == (mode in {"bom", "both"})
    body = written.removeprefix(b"\xef\xbb\xbf")
    assert (b"\r\n" in body) == (mode in {"crlf", "both"})
    if mode in {"crlf", "both"}:
        assert body.count(b"\n") == body.count(b"\r\n")
    assert tomllib.loads(body.decode())["mcp_servers"]["hearth"]["command"] == WINDOWS_PROGRAM
    assert b"# keep this" in body


def test_an_unchanged_file_is_not_rewritten(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    original = b"\xef\xbb\xbf{\r\n}\n"
    path.write_bytes(original)
    before = path.stat().st_mtime_ns
    config = ConfigFile.read(path)
    config.write(original)
    assert path.stat().st_mtime_ns == before


def test_a_new_file_has_no_byte_order_mark(tmp_path: Path) -> None:
    config = ConfigFile.read(tmp_path / "new/mcp.json")
    config.write(b"{}\n")
    assert (tmp_path / "new/mcp.json").read_bytes() == b"{}\n"


class _FakeSocket:
    """Refuses the default port the way each system does; takes any port 0."""

    refuse: type[OSError] | None = None
    options: list[tuple[int, int, int]] = []  # noqa: RUF012 - reset by the test

    def __enter__(self) -> "_FakeSocket":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def setsockopt(self, level: int, name: int, value: int) -> None:
        self.options.append((level, name, value))

    def bind(self, address: tuple[str, int]) -> None:
        if address[1] != 0 and self.refuse is not None:
            raise self.refuse(*_ERRORS[self.refuse])
        self.port = address[1] or 54321

    def getsockname(self) -> tuple[str, int]:
        return ("127.0.0.1", self.port)


_ERRORS = {PermissionError: (10013, "forbidden"), OSError: (errno.EADDRINUSE, "in use")}


@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_a_port_windows_reserves_or_another_program_holds_falls_back(
    error: type[OSError], windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", -7)
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", exclusive, raising=False)
    monkeypatch.setattr(setup_files.socket, "socket", _FakeSocket)
    _FakeSocket.refuse, _FakeSocket.options = error, []
    assert setup_files._available_port() == 54321
    assert _FakeSocket.options == [(socket.SOL_SOCKET, exclusive, 1)]


def test_a_port_error_that_is_not_about_the_port_is_raised(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", -7, raising=False)
    monkeypatch.setattr(setup_files.socket, "socket", _FakeSocket)
    monkeypatch.setitem(_ERRORS, OSError, (10051, "unreachable"))
    _FakeSocket.refuse, _FakeSocket.options = OSError, []
    with pytest.raises(OSError, match="unreachable"):
        setup_files._available_port()


def test_the_port_probe_sets_no_option_where_the_option_does_not_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delattr(socket, "SO_EXCLUSIVEADDRUSE", raising=False)
    monkeypatch.setattr(setup_files.socket, "socket", _FakeSocket)
    _FakeSocket.refuse, _FakeSocket.options = None, []
    assert setup_files._available_port() == 8081
    assert _FakeSocket.options == []


def test_the_github_cli_is_found_in_its_windows_install_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.config import credentials  # noqa: PLC0415

    program_files = tmp_path / "Program Files"
    (program_files / "GitHub CLI").mkdir(parents=True)
    gh = program_files / "GitHub CLI/gh.exe"
    gh.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMFILES", str(program_files))
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    monkeypatch.setattr(credentials.os, "get_exec_path", lambda: [])
    monkeypatch.setattr(
        credentials.shutil,
        "which",
        lambda name: name if Path(name) == program_files / "GitHub CLI/gh" else None,
    )
    assert credentials._gh_executable() == str(program_files / "GitHub CLI/gh")
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "elsewhere"))
    with pytest.raises(ValueError, match="unavailable"):
        credentials._gh_executable()


async def test_credential_helpers_start_without_a_console_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio  # noqa: PLC0415

    from hearth.config import credentials  # noqa: PLC0415
    from hearth.system.spawn import NO_WINDOW  # noqa: PLC0415

    seen: list[dict[str, object]] = []

    async def refuse(*args: str, **kwargs: object) -> None:
        seen.append(kwargs)
        raise FileNotFoundError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    assert await credentials.load_api_key("keychain:service") is None
    assert seen[0]["creationflags"] == NO_WINDOW


@pytest.mark.parametrize(("platform", "offered"), [("win32", False), ("linux", True)])
def test_the_chrome_access_line_is_printed_only_where_that_feature_exists(
    platform: str, offered: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import plan  # noqa: PLC0415
    from hearth.setup.doctor import Check, DoctorReport  # noqa: PLC0415

    async def diagnose(**_: object) -> DoctorReport:
        check = Check(name="Chrome", passed=True, detail="C:/Chrome/chrome.exe")
        return DoctorReport(checks=(check,), exit_code=0)

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(plan, "diagnose", diagnose)
    monkeypatch.setattr(sys, "platform", platform)
    lines: list[str] = []
    assert plan.run_setup(dry_run=False, quick=True, no_search=True, emit=lines.append) == 0
    assert any("browser access on" in line for line in lines) is offered


def test_setup_refuses_a_system_it_does_not_know(monkeypatch: pytest.MonkeyPatch) -> None:
    from hearth.setup import plan  # noqa: PLC0415

    monkeypatch.setattr(sys, "platform", "freebsd14")
    with pytest.raises(ValueError, match="macOS, Linux or Windows"):
        plan.run_setup(dry_run=True, quick=False, no_search=True, emit=lambda _: None)


def test_the_registration_commands_are_powershell_lines_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import plan  # noqa: PLC0415

    monkeypatch.setenv("HEARTH_HOME", WINDOWS_HOME)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(plan, "hearth_home", lambda: Path(WINDOWS_HOME))
    monkeypatch.setattr(plan, "launcher", lambda: Path(WINDOWS_PROGRAM))
    monkeypatch.setattr(setup_agents, "launcher", lambda: Path(WINDOWS_PROGRAM))
    monkeypatch.setattr(setup_agents, "hearth_home", lambda: Path(WINDOWS_HOME))
    lines: list[str] = []
    plan._registration(lines.append)
    assert lines[1] == (
        r'claude mcp add --scope user hearth --env "HEARTH_HOME=C:\Users\A B\hearth home" '
        r'"--" "C:\Users\A B\.local\bin\hearth.exe" mcp'
    )
    assert lines[2].startswith("codex mcp add hearth --env ")
    assert "'" not in "".join(lines[1:3])


class _Chromium:
    executable_path = "bundled/chrome.exe"

    def __init__(self) -> None:
        self.launched: list[dict[str, object]] = []

    async def launch(self, **options: object) -> "_Chromium":
        self.launched.append(options)
        return self

    async def close(self) -> None:
        return None


class _Playwright:
    chromium = _Chromium()

    async def __aenter__(self) -> "_Playwright":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


async def test_doctor_starts_the_browser_it_found_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright import async_api  # noqa: PLC0415

    from hearth.config import Settings  # noqa: PLC0415
    from hearth.setup import doctor  # noqa: PLC0415

    settings, chromium = Settings(), _Chromium()
    monkeypatch.setattr(_Playwright, "chromium", chromium)
    monkeypatch.setattr(async_api, "async_playwright", _Playwright)
    monkeypatch.setattr(sys, "platform", "win32")
    chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    seen: list[tuple[object, object]] = []

    def discover(override: object, bundled: object, **kwargs: object) -> Path | None:
        seen.append((override, bundled))
        return Path(chrome)

    monkeypatch.setattr(doctor, "discover_chrome", discover)
    check = await doctor._chrome_check(settings)
    assert check.passed and chrome in check.detail
    assert seen == [(None, Path("bundled/chrome.exe"))]
    assert chromium.launched[0]["executable_path"] == chrome
    assert chromium.launched[0]["headless"] is True

    monkeypatch.setattr(doctor, "discover_chrome", lambda *a, **k: None)
    missing = await doctor._chrome_check(settings)
    assert not missing.passed
    assert "Install Google Chrome, or run" in missing.detail
    assert "playwright install chromium" in missing.detail
    assert "chmod" not in missing.detail


def test_doctor_names_the_powershell_command_for_stray_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hearth.setup import doctor  # noqa: PLC0415

    monkeypatch.setattr(doctor, "stray_pids", lambda *a, **k: (11, 22))
    monkeypatch.setattr(sys, "platform", "win32")
    assert doctor._stray_check().detail == "To end: Stop-Process -Id 11,22"
    monkeypatch.setattr(sys, "platform", "linux")
    assert doctor._stray_check().detail == "To end: kill -TERM 11 22"
