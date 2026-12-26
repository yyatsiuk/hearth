"""The Chrome Web Store copy of the extension: its package, its native host and its limits."""

import json
import shlex
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from hearth.config import Settings
from hearth.config.daemon_paths import DaemonPaths
from hearth.connected_browser import install as staging
from hearth.connected_browser import native, package
from hearth.connected_browser.install import install, other_store_host, uninstall
from hearth.connected_browser.protocol import EXTENSION_ID, STORE_EXTENSION_ID
from hearth.connected_browser.status import details, render, store_notice
from tests.support.platform import needs_connected_browser

STORE_ID = "a" * 32
ROOT = Path(__file__).parents[2]


def test_package_is_the_same_bytes_every_time_and_holds_only_listed_files(tmp_path: Path) -> None:
    first = package.build(tmp_path / "one")
    second = package.build(tmp_path / "two")
    version = json.loads((staging.EXTENSION_ASSETS / "manifest.json").read_bytes())["version"]
    assert first.name == f"hearth-extension-{version}.zip"
    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        assert archive.namelist() == sorted(package.FILES)
        assert {i.date_time for i in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        manifest = json.loads(archive.read("manifest.json"))
        binding = json.loads(archive.read("binding.json"))
        worker = archive.read("background.js")
    assert "key" not in manifest and "optional_host_permissions" not in manifest
    # Chrome's own install warning names all sites, so nothing is left to allow afterwards.
    assert manifest["host_permissions"] == ["http://*/*", "https://*/*"]
    assert binding == {"host": "com.hearth.reader"}
    # No build number: the worker never reports one, so the daemon never asks it to reload.
    assert b"'HEARTH_STAGED_BUILD'" in worker and "version_name" not in manifest
    assert len(manifest["name"]) <= 75 and len(manifest["description"]) <= 132


@pytest.mark.parametrize(
    ("name", "body", "reason"),
    [
        ("binding.json", b'{"host": "com.hearth.reader_0123456789ab"}', "binding.json"),
        ("notes.txt", b"x", "list"),
    ],
)
def test_package_refuses_what_the_store_must_not_get(name: str, body: bytes, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        package.verify(package.files() | {name: body})


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"key": "synthetic"}, "key"),
        ({"version_name": "0" * 64}, "one computer"),
        ({"host_permissions": ["https://*/*"]}, "all sites"),
        ({"host_permissions": ["http://*/*", "https://*/*", "file:///*"]}, "all sites"),
        ({"optional_host_permissions": ["http://*/*"]}, "all sites"),
    ],
)
def test_package_refuses_a_manifest_with_other_access(
    change: dict[str, object], reason: str
) -> None:
    files = package.files()
    manifest = json.loads(files["manifest.json"]) | change
    with pytest.raises(ValueError, match=reason):
        package.verify(files | {"manifest.json": json.dumps(manifest).encode()})


def test_the_folder_copy_still_asks_for_sites_later() -> None:
    manifest = json.loads((staging.EXTENSION_ASSETS / "manifest.json").read_bytes())
    assert "host_permissions" not in manifest
    assert manifest["optional_host_permissions"] == ["http://*/*", "https://*/*"]


def test_icons_have_their_named_sizes_and_the_store_padding() -> None:
    manifest = json.loads((staging.EXTENSION_ASSETS / "manifest.json").read_bytes())
    assert set(manifest["icons"]) == {"16", "32", "48", "128"}
    for size, name in manifest["icons"].items():
        with Image.open(staging.EXTENSION_ASSETS / name) as image:
            assert image.size == (int(size), int(size))
            if size == "128":
                left, top, right, bottom = image.getchannel("A").getbbox()
                assert left >= 16 and top >= 16 and right <= 112 and bottom <= 112
                assert bottom - top >= 94


def test_store_listing_texts_match_the_manifest() -> None:
    manifest = json.loads((staging.EXTENSION_ASSETS / "manifest.json").read_bytes())
    listing = (ROOT / "docs/store/LISTING.md").read_text(encoding="utf-8")
    assert manifest["name"] in listing and manifest["description"] in listing
    for permission in manifest["permissions"]:
        assert f"`{permission}`" in listing
    instructions = listing.split("## Test instructions", 1)[1].split("\n## ", 1)[0]
    assert len(" ".join(instructions.split())) <= 500


def _layout(tmp_path: Path, home: str) -> DaemonPaths:
    (tmp_path / "chrome").mkdir(mode=0o700, exist_ok=True)
    return DaemonPaths(home=tmp_path / home, install_id=home)


def _shared(tmp_path: Path) -> Path:
    return tmp_path / "chrome/NativeMessagingHosts/com.hearth.reader.json"


@needs_connected_browser
def test_a_plain_install_lets_the_store_copy_in(tmp_path: Path) -> None:
    extension = install(_layout(tmp_path, "one"), tmp_path / "chrome")
    manifest = json.loads(_shared(tmp_path).read_bytes())
    assert manifest["allowed_origins"] == [f"chrome-extension://{STORE_EXTENSION_ID}/"]
    assert manifest["path"] == str(extension.parent / "native-host")


@needs_connected_browser
def test_empty_store_id_registers_nothing_new(tmp_path: Path) -> None:
    layout = _layout(tmp_path, "one")
    extension = install(layout, tmp_path / "chrome", store_id="")
    assert not _shared(tmp_path).exists()
    assert "--store-id" not in (extension.parent / "native-host").read_text(encoding="utf-8")


@needs_connected_browser
def test_store_host_follows_the_last_install_and_only_its_owner_removes_it(
    tmp_path: Path,
) -> None:
    first, second = _layout(tmp_path, "one"), _layout(tmp_path, "two")
    one = install(first, tmp_path / "chrome", store_id=STORE_ID).parent
    manifest = json.loads(_shared(tmp_path).read_bytes())
    assert manifest["name"] == "com.hearth.reader"
    assert manifest["path"] == str(one / "native-host")
    assert manifest["allowed_origins"] == [f"chrome-extension://{STORE_ID}/"]
    command = shlex.split((one / "native-host").read_text(encoding="utf-8").splitlines()[-1])
    assert command[command.index("--store-id") + 1] == STORE_ID
    assert not other_store_host(first)

    two = install(second, tmp_path / "chrome", store_id=STORE_ID).parent
    assert json.loads(_shared(tmp_path).read_bytes())["path"] == str(two / "native-host")
    assert other_store_host(first) == str(two / "native-host")
    state = {"connected": False, "origins": (), "busy": False, "idle_expires_at": None}
    assert str(two / "native-host") in render(
        details(Settings(), state) | {"store_notice": store_notice(first)}
    )

    uninstall(first)
    assert _shared(tmp_path).exists()
    uninstall(second)
    assert not _shared(tmp_path).exists()


def test_native_host_accepts_the_folder_id_and_the_store_id_only() -> None:
    known = {f"chrome-extension://{name}/" for name in (EXTENSION_ID, STORE_EXTENSION_ID)}
    assert len(known) == 2
    assert native.allowed_origins("") == known
    assert native.allowed_origins(STORE_ID) == known | {f"chrome-extension://{STORE_ID}/"}


@pytest.mark.parametrize(
    ("greeting", "update"),
    [
        (b'{"type":"hello","version":2,"connected":true}', "hearth"),
        (b'{"type":"keepalive","profile":true,"hello":{"version":2}}', "hearth"),
        (b'{"type":"a_new_message"}', "hearth"),
        (b'{"type":"hello","version":0,"connected":true}', "extension"),
        (b"not json", "hearth"),
    ],
)
def test_a_protocol_mismatch_names_the_side_to_update(greeting: bytes, update: str) -> None:
    assert native.outdated_side(greeting) == update
