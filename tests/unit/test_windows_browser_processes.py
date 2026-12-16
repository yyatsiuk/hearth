"""Finding and ending Chrome where there is no ps, no pgrep and no process group."""

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from hearth.config import BrowserSettings
from hearth.daemon import processes
from hearth.engine.browser import driver
from hearth.setup import stray_chrome


def _process(executable: str, *args: str) -> Mock:
    process = Mock(spec=psutil.Process)
    process.exe.return_value = executable
    process.cmdline.return_value = [executable, *args]
    return process


@pytest.mark.parametrize("name", ["chrome.exe", "msedge.exe", "headless_shell.exe", "Chrome.EXE"])
def test_windows_browsers_are_recognised_by_their_program_name(tmp_path: Path, name: str) -> None:
    process = _process(f"C:/Apps/{name}", f"--user-data-dir={tmp_path}")
    owned = processes.identify(process)
    assert owned is not None and owned.kind == "Chrome"


def test_python_exe_and_pythonw_exe_run_the_daemon(tmp_path: Path) -> None:
    for name in ("python.exe", "pythonw.exe"):
        process = _process(f"C:/Py/{name}", "-m", "hearth.daemon", "--home", str(tmp_path))
        owned = processes.identify(process)
        assert owned is not None and owned.kind == "hearth daemon"


def test_a_launcher_and_its_interpreter_are_both_ended_and_neither_is_missed(
    monkeypatch, tmp_path: Path
) -> None:
    # In a virtual environment one daemon is two processes with one command line. Ending the
    # launcher ends the interpreter with it, so the second may already be gone.
    args = ("-m", "hearth.daemon", "--home", str(tmp_path))
    launcher = _process("C:/venv/Scripts/python.exe", *args)
    interpreter = _process("C:/Python/python.exe", *args)
    items = [processes.identify(launcher), processes.identify(interpreter)]
    assert all(items)
    ended = []

    def end_launcher() -> None:
        ended.append("launcher")
        interpreter.cmdline.side_effect = psutil.NoSuchProcess(2)

    launcher.terminate.side_effect = end_launcher
    monkeypatch.setattr(processes.psutil, "wait_procs", lambda procs, timeout: (procs, []))
    processes.terminate(item for item in items if item)
    assert ended == ["launcher"]
    interpreter.terminate.assert_not_called()


def test_on_windows_roots_are_decided_by_comparing_paths_not_spelling(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(processes.sys, "platform", "win32")
    seen = []
    inside = processes.OwnedProcess(Mock(), (tmp_path / "chrome" / "hearth-a").resolve(), "Chrome")
    outside = processes.OwnedProcess(Mock(), (tmp_path / "elsewhere").resolve(), "Chrome")

    def fake(pattern: str, custom: Path | None = None) -> list[processes.OwnedProcess]:
        seen.append(pattern)
        return [inside, outside]

    monkeypatch.setattr(processes, "find_processes", fake)
    assert processes.under_roots((tmp_path / "chrome",)) == [inside]
    assert seen == ["(--user-data-dir=|--home )"]


def _marked(root: Path, name: str, pid: int) -> Path:
    profile = root / name
    profile.mkdir(parents=True)
    (profile / "hearth-owner.json").write_text(json.dumps({"pid": pid}), encoding="utf-8")
    (profile / "Default").mkdir()
    return profile


def test_leftover_profiles_of_dead_owners_are_removed_and_the_rest_kept(tmp_path: Path) -> None:
    dead = 2**22 + 12345
    assert not psutil.pid_exists(dead)
    gone = _marked(tmp_path, "hearth-aaaa", dead)
    gone_daemon = _marked(tmp_path, "hearthd-bbbb", dead)
    gone_recovery = _marked(tmp_path, "hearth-recovery-cccc", dead)
    alive = _marked(tmp_path, "hearth-dddd", os.getpid())
    kept = _marked(tmp_path, "hearth-keep-" + "e" * 64, dead)
    unmarked = tmp_path / "hearth-ffff"
    unmarked.mkdir()
    driver.remove_dead_profiles(tmp_path)
    assert not (gone.exists() or gone_daemon.exists() or gone_recovery.exists())
    assert alive.exists() and kept.exists() and unmarked.exists()


def test_a_profile_that_stays_in_use_keeps_its_marker_for_the_next_start(
    monkeypatch, tmp_path: Path
) -> None:
    profile = _marked(tmp_path, "hearth-aaaa", 2**22 + 12345)

    def partly(path: Path) -> None:
        (path / "hearth-owner.json").unlink()
        raise PermissionError(5, "in use")

    monkeypatch.setattr(driver, "remove_tree", partly)
    driver.remove_dead_profiles(tmp_path)
    assert json.loads((profile / "hearth-owner.json").read_text(encoding="utf-8"))["pid"]


async def test_a_profile_still_in_use_is_logged_and_never_fails(monkeypatch, tmp_path, caplog):
    def refuse(path: Path) -> None:
        raise PermissionError(32, "in use")

    monkeypatch.setattr(driver, "remove_tree", refuse)
    with caplog.at_level(logging.WARNING, logger=driver.log.name):
        await driver.ChromeManager()._remove_profile(tmp_path)
    assert "Chrome profile cleanup failed: PermissionError" in caplog.text


def test_devtools_port_file_that_chrome_still_holds_is_read_later(monkeypatch, tmp_path) -> None:
    (tmp_path / "DevToolsActivePort").write_text("9222\n/devtools/browser/abc\n", encoding="utf-8")

    def held(self: Path, **kwargs: object) -> str:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "read_text", held)
    assert driver.devtools_socket_url(tmp_path) is None


def _manager(monkeypatch, chrome_app: Path | None, bundled: Path) -> driver.ChromeManager:
    manager = driver.ChromeManager(BrowserSettings(chrome_app=chrome_app))
    manager._playwright = SimpleNamespace(chromium=SimpleNamespace(executable_path=str(bundled)))
    monkeypatch.setattr(driver.sys, "platform", "win32")
    return manager


def test_windows_launches_an_installed_browser_and_lets_playwright_pick_its_own(
    monkeypatch, tmp_path
) -> None:
    bundled = tmp_path / "bundled" / "chrome.exe"
    installed = tmp_path / "Chrome" / "chrome.exe"
    manager = _manager(monkeypatch, None, bundled)
    chosen = {"found": installed}
    monkeypatch.setattr(driver, "discover_chrome", lambda override, fallback: chosen["found"])
    monkeypatch.setattr(driver, "chrome_executable", lambda path: path)
    assert manager._headless_executable() == installed
    chosen["found"] = bundled
    assert manager._headless_executable() is None
    chosen["found"] = None
    assert manager._headless_executable() is None


def test_an_override_is_launched_even_when_it_is_the_bundled_browser(monkeypatch, tmp_path) -> None:
    bundled = tmp_path / "chrome.exe"
    manager = _manager(monkeypatch, bundled, bundled)
    monkeypatch.setattr(driver, "discover_chrome", lambda override, fallback: bundled)
    monkeypatch.setattr(driver, "chrome_executable", lambda path: path)
    assert manager._headless_executable() == bundled


def test_the_program_name_of_an_override_is_searched_for_too() -> None:
    names = driver.ChromeManager(BrowserSettings(chrome_app=Path("C:/Apps/Brave.exe")))
    assert "brave" in names._browser_names() and "msedge" in names._browser_names()


def test_a_stray_test_profile_is_found_under_the_windows_temp_folder(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(stray_chrome.sys, "platform", "win32")
    monkeypatch.setattr(stray_chrome, "user_name", lambda: "Some User")
    monkeypatch.setattr(stray_chrome.tempfile, "gettempdir", lambda: str(tmp_path))
    run = tmp_path / "pytest-of-Some User" / "pytest-3"
    profile = run / "test_x" / "chrome" / "hearth-a"
    profile.mkdir(parents=True)
    assert stray_chrome._test_root(profile.resolve()) == run.resolve()
    assert stray_chrome._test_root((tmp_path / "other" / "hearth-a").resolve()) is None
