import asyncio
import struct
from pathlib import Path

import pytest

from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.native import read_frame
from hearth.daemon.paths import DaemonPaths


def test_install_upgrades_owned_launcher_and_removes_partial_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    extension = install(layout, chrome)
    launcher = extension.parent / "native-host"
    previous = launcher.read_text()
    assert " -P -m hearth.connected_browser.native " in previous
    monkeypatch.setattr("hearth.connected_browser.install.sys.executable", "/synthetic/python")
    assert install(layout, chrome) == extension
    assert launcher.read_text() != previous and "/synthetic/python" in launcher.read_text()
    (extension / "worker.js").unlink()  # A partial stage remains removable.
    uninstall(layout)
    assert not launcher.exists()
    assert not list((chrome / "NativeMessagingHosts").iterdir())


async def test_native_frame_refuses_large_body_before_reading_it() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("=I", 64 * 1024 * 1024))
    with pytest.raises(ValueError, match="size"):
        await read_frame(reader)


def test_install_refuses_symlink_and_modified_owned_asset(tmp_path: Path) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(chrome, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        install(layout, link)
    extension = install(layout, chrome)
    changed = extension / "worker.js"
    changed.write_text("User modification, preserve it.")
    with pytest.raises(ValueError, match="modified"):
        install(layout, chrome)
    with pytest.raises(ValueError, match="modified"):
        uninstall(layout)
    assert changed.read_text() == "User modification, preserve it."


@pytest.mark.parametrize(
    ("platform", "stable", "second"),
    [
        (
            "darwin",
            "Library/Application Support/Google/Chrome",
            "Library/Application Support/Chromium",
        ),
        ("linux", ".config/google-chrome", ".config/chromium"),
    ],
)
def test_install_discovers_one_data_root_and_requires_a_choice_for_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, stable: str, second: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CHROME_CONFIG_HOME", raising=False)
    monkeypatch.setattr("hearth.connected_browser.install.sys.platform", platform)
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    with pytest.raises(ValueError, match="--chrome-user-data-dir"):
        install(layout)
    first, other = tmp_path / stable, tmp_path / second
    for root in (first, other):
        root.mkdir(parents=True, mode=0o700)
    with pytest.raises(ValueError, match="--chrome-user-data-dir") as error:
        install(layout)
    assert str(first) in str(error.value) and str(other) in str(error.value)
    assert not list(tmp_path.rglob("NativeMessagingHosts"))
    other.rmdir()
    extension = install(layout)
    assert list((first / "NativeMessagingHosts").glob("*.json"))
    other.mkdir(mode=0o700)
    assert install(layout) == extension  # Update the same recorded browser.
    assert not (other / "NativeMessagingHosts").exists()
