"""The guided loading of the Chrome extension. Nothing here opens a window."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import extension_dir, stage_path
from hearth.setup import chrome_access, extension_load
from hearth.system import chrome_window

_APP = "/Applications/Google Chrome.app"


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    ran: list[list[str]] = []
    monkeypatch.setattr(chrome_window.sys, "platform", "darwin")
    monkeypatch.setattr(chrome_window.Path, "home", lambda: tmp_path)

    def run(command: list[str], **_: object) -> SimpleNamespace:
        ran.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(chrome_window.subprocess, "run", run)
    return ran


def _data(tmp_path: Path) -> Path:
    return tmp_path / "Library/Application Support/Google/Chrome"


def test_a_chrome_that_is_not_running_is_started_on_the_extensions_page(
    mac: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(chrome_window, "_running", lambda: [])
    assert chrome_window.show_extensions_page(tmp_path / "own") == "page"
    address = ["chrome://extensions", "--args", f"--user-data-dir={tmp_path / 'own'}"]
    assert mac == [["open", "-n", "-a", "Google Chrome", *address]]


def test_the_page_is_opened_only_in_the_persons_chrome(
    mac: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    person = chrome_window._Running("Google Chrome", _APP, None)
    other = chrome_window._Running("Google Chrome", _APP, tmp_path / "another")
    monkeypatch.setattr(chrome_window, "_running", lambda: [person, other])
    assert chrome_window.show_extensions_page(_data(tmp_path)) == "page"
    assert mac.pop() == ["open", "-a", _APP, "chrome://extensions"]
    # macOS hands an address to the Chrome that started first. When that is not the person's,
    # only a window of theirs is brought up.
    monkeypatch.setattr(chrome_window, "_running", lambda: [other, person])
    assert chrome_window.show_extensions_page(_data(tmp_path)) == "window"
    assert mac.pop() == ["open", "-n", "-a", _APP]


def test_a_temporary_copy_of_chrome_is_opened_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = "/tmp/clone/Google Chrome.app.bundle/Contents/MacOS/Google Chrome"
    info = {"exe": exe, "cmdline": [exe], "create_time": 1.0}
    monkeypatch.setattr(
        chrome_window.psutil, "process_iter", lambda _: [SimpleNamespace(info=info)]
    )
    assert chrome_window._running() == [
        chrome_window._Running("Google Chrome", "Google Chrome", None)
    ]


def test_linux_opens_a_window_because_chrome_drops_the_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[list[str]] = []
    monkeypatch.setattr(chrome_window.sys, "platform", "linux")
    monkeypatch.setattr(chrome_window, "session_environment", lambda: {"DISPLAY": ":0"})
    monkeypatch.setattr(chrome_window.shutil, "which", lambda name, **_: f"/usr/bin/{name}")
    monkeypatch.setattr(chrome_window.subprocess, "Popen", lambda cmd, **_: started.append(cmd))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("CHROME_CONFIG_HOME", raising=False)
    assert chrome_window.show_extensions_page(tmp_path / "google-chrome") == "window"
    assert started.pop() == ["/usr/bin/google-chrome"]
    assert chrome_window.show_folder(tmp_path / "stage" / "Hearth extension")
    assert started.pop() == ["/usr/bin/xdg-open", str(tmp_path / "stage")]


def _fake_desktop(monkeypatch: pytest.MonkeyPatch, *, page: str) -> list[str]:
    copied: list[str] = []
    monkeypatch.setattr(extension_load, "show_extensions_page", lambda directory: page)
    monkeypatch.setattr(extension_load, "show_folder", lambda folder: True)
    monkeypatch.setattr(extension_load, "copy", lambda text: copied.append(text) is None)
    return copied


def test_steps_name_only_what_is_left(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "Hearth extension"
    copied = _fake_desktop(monkeypatch, page="page")
    text = "\n".join(extension_load.load_steps(folder, tmp_path))
    assert copied == [str(folder)] and "1. " in text and "2. " in text and "3. " not in text
    assert "paste it in the address bar" not in text
    copied = _fake_desktop(monkeypatch, page="window")
    text = "\n".join(extension_load.load_steps(folder, tmp_path))
    assert copied == ["chrome://extensions"] and "3. " in text and str(folder) in text
    assert "Chrome Web Store" in text


def _states(monkeypatch: pytest.MonkeyPatch, *states: dict[str, object]) -> None:
    queue = list(states)
    monkeypatch.setattr(
        extension_load, "_status", lambda: queue.pop(0) if len(queue) > 1 else queue[0]
    )
    clock = [0.0]
    monkeypatch.setattr(extension_load.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        extension_load.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )


def test_a_loaded_extension_is_reported_and_nothing_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    copied = _fake_desktop(monkeypatch, page="page")
    _states(monkeypatch, {"connected": True, "any_site_active": True})
    lines: list[str] = []
    extension_load.guide(
        tmp_path, tmp_path, emit=lines.append, headline="who may read", about="which Chrome"
    )
    assert lines == ["who may read", extension_load.WORKING] and not copied


def test_the_wait_ends_with_the_next_step(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    _fake_desktop(monkeypatch, page="page")
    _states(monkeypatch, {"connected": False})
    lines: list[str] = []
    extension_load.guide(tmp_path, tmp_path, emit=lines.append)
    assert lines[-1] == extension_load.NOT_YET
    _states(
        monkeypatch,
        {"connected": False},
        {"connected": False},
        {"connected": True, "any_site_active": True},
    )
    lines.clear()
    extension_load.guide(tmp_path, tmp_path, emit=lines.append)
    assert lines[-1] == extension_load.WORKING
    monkeypatch.setattr(
        extension_load.time, "sleep", lambda s: (_ for _ in ()).throw(KeyboardInterrupt)
    )
    _states_only = {"connected": False}
    monkeypatch.setattr(extension_load, "_status", lambda: _states_only)
    lines.clear()
    extension_load.guide(tmp_path, tmp_path, emit=lines.append)
    assert lines[-1] == extension_load.STOPPED


def test_an_extension_from_the_store_connects_and_the_person_chooses_sites_in_chrome(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    copied = _fake_desktop(monkeypatch, page="page")
    away, there = {"connected": False}, {"connected": True, "any_site_active": False}
    # Its open window looks for hearth every two seconds and then waits for the first answer.
    _states(monkeypatch, away, away, away, away, there)
    lines: list[str] = []
    extension_load.guide(tmp_path, tmp_path, emit=lines.append, headline="who may read")
    assert lines == [extension_load.LOOKING, "who may read", extension_load.CHOOSE]
    assert not copied  # nothing opened: a second copy is not wanted
    assert extension_load.time.monotonic() < 15


def test_a_store_copy_is_never_told_to_load_a_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    copied = _fake_desktop(monkeypatch, page="page")
    _states(monkeypatch, {"connected": False})
    lines: list[str] = []
    extension_load.guide(tmp_path, tmp_path, emit=lines.append, from_store=True)
    assert lines == [
        extension_load.LOOKING,
        extension_load.OPEN_WINDOW,
        extension_load.WAITING,
        extension_load.NOT_YET_STORE,
    ]
    assert not copied


def test_a_script_with_the_store_copy_is_sent_to_its_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)

    async def no_daemon() -> None:
        pass

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    lines: list[str] = []
    chrome_access.turn_on_guided(lines.append, chrome, start=no_daemon, from_store=True)
    assert len(lines) == 1 and extension_load.OPEN_WINDOW in lines[0]
    assert "Load unpacked" not in lines[0] and "Developer mode" not in lines[0]


def test_an_older_build_gets_the_time_to_reload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    old = {"connected": True, "needs_resource_filter": True, "any_site_active": False}
    _states(monkeypatch, *[old] * 7, {"connected": True, "any_site_active": True})
    lines: list[str] = []
    extension_load.guide(tmp_path, tmp_path, emit=lines.append)
    assert lines == [extension_load.WORKING]


def test_new_installs_get_a_folder_with_a_name_and_old_ones_keep_theirs(tmp_path: Path) -> None:
    assert extension_dir(tmp_path).name == "Hearth extension"
    (tmp_path / "extension").mkdir()
    assert extension_dir(tmp_path).name == "extension"


@pytest.mark.skipif(chrome_window.sys.platform == "win32", reason="no connected browser")
def test_an_agent_or_script_gets_the_printed_steps_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)

    async def no_daemon() -> None:
        pass

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr(chrome_access, "guide", lambda *a, **k: pytest.fail("guided a script"))
    lines: list[str] = []
    chrome_access.turn_on_guided(lines.append, chrome, start=no_daemon)
    assert len(lines) == 1 and "1. In your Chrome, open chrome://extensions" in lines[0]
    assert str(extension_dir(stage_path(paths()))) in lines[0]
