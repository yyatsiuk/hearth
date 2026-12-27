"""Build the Chrome Web Store package: `python -m hearth.connected_browser.package [DIR]`.

The folder install is made for one computer (install.py). The store package is the same file
for everybody: a fixed native host name, no `key` (the store gives the item its ID), no build
number (the store updates it), and access to all sites from the installation, which Chrome's own
warning names. The icons are renders of assets/hearth-icon*.svg.
"""

import argparse
import io
import json
import zipfile
from pathlib import Path
from types import MappingProxyType

from hearth.connected_browser.install import EXTENSION_ASSETS
from hearth.connected_browser.protocol import STORE_HOST_NAME

FILES = frozenset(
    {
        "access.js",
        "activation.js",
        "background.js",
        "binding.json",
        "hearth-icon-16.svg",
        "icon128.png",
        "icon16.png",
        "icon32.png",
        "icon48.png",
        "main-document.js",
        "manifest.json",
        "origins.js",
        "owned-tab.js",
        "owner-check.js",
        "picture.css",
        "popup.css",
        "popup.html",
        "popup.js",
        "reconnect.js",
        "request-log.js",
        "setup.js",
        "situation.js",
        "situations.js",
        "tab-file.js",
    }
)
_ALL_SITES = ["http://*/*", "https://*/*"]
_BINDING = MappingProxyType({"host": STORE_HOST_NAME})
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)


def files(source: Path = EXTENSION_ASSETS) -> dict[str, bytes]:
    assets = {item.name: item.read_bytes() for item in source.iterdir() if item.is_file()}
    manifest = json.loads(assets["manifest.json"])
    manifest.pop("key", None)
    if "optional_host_permissions" in manifest:
        manifest["host_permissions"] = manifest.pop("optional_host_permissions")
    assets["manifest.json"] = json.dumps(manifest, indent=2).encode() + b"\n"
    assets.setdefault("binding.json", json.dumps(dict(_BINDING)).encode())
    return assets


def verify(assets: dict[str, bytes]) -> None:
    """Refuse what the store must not get, or what was made for one computer."""
    if set(assets) != FILES:
        unlisted, missing = sorted(set(assets) - FILES), sorted(FILES - set(assets))
        raise ValueError(f"Files differ from the list. Unlisted: {unlisted}. Missing: {missing}.")
    manifest = json.loads(assets["manifest.json"])
    if "key" in manifest:
        raise ValueError("The store refuses a manifest with a key.")
    if "version_name" in manifest:
        raise ValueError("This manifest was staged for one computer.")
    if manifest.get("host_permissions") != _ALL_SITES or "optional_host_permissions" in manifest:
        raise ValueError("The store copy asks for all sites at install, and for nothing later.")
    if json.loads(assets["binding.json"]) != dict(_BINDING):
        raise ValueError(f"binding.json must name {STORE_HOST_NAME} and nothing else.")


def build(out_dir: Path, source: Path = EXTENSION_ASSETS) -> Path:
    assets = files(source)
    verify(assets)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(assets):
            entry = zipfile.ZipInfo(name, _FIXED_DATE)
            entry.create_system = 3  # The same bytes whichever system builds.
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, assets[name], zipfile.ZIP_DEFLATED, 9)
    version = json.loads(assets["manifest.json"])["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"hearth-extension-{version}.zip"
    target.write_bytes(buffer.getvalue())
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Chrome Web Store package")
    parser.add_argument("out_dir", type=Path, nargs="?", default=Path("dist"))
    print(build(parser.parse_args().out_dir))


if __name__ == "__main__":
    main()
