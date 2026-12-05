import asyncio
import json
import shutil
import struct
from pathlib import Path

import pytest

from hearth.config.daemon_paths import DaemonPaths, paths
from hearth.connected_browser import install as staging
from hearth.connected_browser import lease, native
from hearth.connected_browser.install import install, uninstall
from hearth.connected_browser.native import read_frame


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
    (extension / "background.js").unlink()  # A partial stage remains removable.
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
    changed = extension / "background.js"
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


def test_only_a_complete_changed_stage_publishes_a_new_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    extension = install(layout, chrome)
    marker = extension.parent / "build"
    first = marker.read_text()
    assert json.loads((extension / "manifest.json").read_bytes())["version_name"] == first
    assert first in (extension / "background.js").read_text()
    install(layout)
    assert marker.read_text() == first

    source = tmp_path / "package-assets"
    shutil.copytree(staging.EXTENSION_ASSETS, source)
    (source / "popup.html").write_text("<title>Second build</title>")
    monkeypatch.setattr(staging, "EXTENSION_ASSETS", source)
    write = staging._write

    def interrupted(path: Path, body: bytes, mode: int = 0o600) -> None:
        if path.name == "native-host":
            raise OSError("fixture interrupted stage")
        write(path, body, mode)

    with monkeypatch.context() as patch:
        patch.setattr(staging, "_write", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            install(layout)
    assert not marker.exists()
    install(layout)
    assert (
        marker.read_text() != first
        and marker.read_text() in (extension / "background.js").read_text()
    )


def test_retiring_an_asset_checks_ownership_and_survives_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "package"
    shutil.copytree(staging.EXTENSION_ASSETS, source)
    (source / "worker.js").write_bytes(b"// old entry point")
    monkeypatch.setattr(staging, "EXTENSION_ASSETS", source)
    layout = DaemonPaths(home=tmp_path / "hearth", install_id="test")
    profile = tmp_path / "chrome"
    profile.mkdir(mode=0o700)
    extension = install(layout, profile)
    old = extension / "worker.js"
    other = extension / "owner.txt"
    other.write_text("keep")
    (source / old.name).unlink()
    old.write_text("modified locally")
    with pytest.raises(ValueError, match="modified"):
        install(layout)
    assert old.read_text() == "modified locally"

    old.write_bytes(b"// old entry point")
    write = staging._write

    def interrupted(path: Path, body: bytes, mode: int = 0o600) -> None:
        if path.name == "build":
            raise OSError("fixture stopped before publish")
        write(path, body, mode)

    with monkeypatch.context() as patch:
        patch.setattr(staging, "_write", interrupted)
        with pytest.raises(OSError, match="before publish"):
            install(layout)
    assert not old.exists() and not (extension.parent / "build").exists()
    assert str(old) in json.loads((extension.parent / "installation.json").read_bytes())
    install(layout)
    assert str(old) not in json.loads((extension.parent / "installation.json").read_bytes())
    assert other.read_text() == "keep"


def test_staged_native_launcher_follows_the_home_socket(monkeypatch) -> None:
    layout = paths()
    reached = []

    async def relay(address: Path) -> None:
        reached.append(address)

    origin = f"chrome-extension://{native.EXTENSION_ID}/"
    monkeypatch.setattr(native, "relay", relay)
    monkeypatch.setattr("sys.argv", ["native-host", "--socket", str(layout.install_socket), origin])
    native.main()
    assert reached == [layout.socket]


def test_explicit_browser_pause_follows_the_home_across_installations(monkeypatch) -> None:
    layout = paths()
    layout.lock.parent.mkdir()
    previous = layout.model_copy(update={"install_id": "1234abcd"}).install_lock
    previous.with_suffix(".browser-paused").touch()
    assert lease.cli_paused()
    lease.set_cli_pause(False)
    assert not lease.cli_paused()
    lease.set_cli_pause(True)
    monkeypatch.setattr(
        lease, "paths", lambda: layout.model_copy(update={"install_id": "abababab"})
    )
    assert lease.cli_paused()
