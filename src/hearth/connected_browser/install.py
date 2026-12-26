"""Stage owned extension assets and register a native host for a chosen Chrome install."""

import hashlib
import json
import os
import shlex
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hearth.config import Settings
from hearth.config.daemon_paths import DaemonPaths
from hearth.connected_browser import protocol
from hearth.connected_browser.protocol import EXTENSION_ID, STORE_HOST_NAME
from hearth.system.files import owned_by_user, replace, writable_by_others
from hearth.system.locks import directory_lock

EXTENSION_ASSETS = Path(__file__).with_name("extension")


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _safe(path: Path, *, directory: bool = False) -> None:
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Refusing a symlink in the browser installation path")
    info = path.stat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not owned_by_user(info) or not kind(info.st_mode) or writable_by_others(info):
        raise ValueError(
            "Browser installation path must be owned by this user and not shared-writable"
        )


def _write(path: Path, body: bytes, mode: int = 0o600) -> None:
    temporary = path.with_name(path.name + ".new")
    # These are private Hearth-owned directories. Refuse links even for temporary files.
    if temporary.is_symlink():
        raise ValueError("Refusing a linked installation temporary file")
    temporary.write_bytes(body)
    temporary.chmod(mode)
    replace(temporary, path)


def stage_path(paths: DaemonPaths) -> Path:
    return paths.home / "browser" / _digest(str(paths.install_socket).encode())[:12]


def extension_dir(stage: Path) -> Path:
    """The folder Chrome loads. A person drags it, so its name says whose it is."""
    # Chrome keeps the path it loaded: an installation made with the first name stays there.
    older = stage / "extension"
    return older if older.is_dir() else stage / "Hearth extension"


def installation_state(paths: DaemonPaths) -> str:
    """Report the staged bridge. Only a live native connection proves Chrome loaded it."""
    stage = stage_path(paths)
    record = stage / "installation.json"
    if not record.exists():
        return "missing"
    try:
        files = json.loads(record.read_text(encoding="utf-8"))
        if (
            isinstance(files, dict)
            and str(extension_dir(stage) / "manifest.json") in files
            and str(stage / "native-host") in files
            and any(Path(p).name == f"com.hearth.reader_{stage.name}.json" for p in files)
            and all(Path(p).is_file() for p in files)
        ):
            return "staged"
    except (OSError, ValueError, TypeError):
        pass  # A partial or unreadable installation needs the install step again.
    return "incomplete"


def registered_directory(stage: Path) -> Path | None:
    # Reinstall into the previously selected browser, including custom data roots.
    record = stage / "installation.json"
    if record.exists():
        _safe(record)
        for name in json.loads(record.read_text(encoding="utf-8")):
            path = Path(name)
            if (
                path.name == f"com.hearth.reader_{stage.name}.json"
                and path.parent.name == "NativeMessagingHosts"
            ):
                return path.parent.parent

    return None


def chrome_directories() -> list[Path]:
    """The data directories of the Chrome builds on this computer, ordinary Chrome first."""
    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
        names = (
            "Google/Chrome",
            "Google/Chrome Beta",
            "Google/Chrome Dev",
            "Google/Chrome Canary",
            "Google/ChromeForTesting",
            "Chromium",
        )
    else:
        base = Path(
            os.getenv("CHROME_CONFIG_HOME")
            or os.getenv("XDG_CONFIG_HOME")
            or Path.home() / ".config"
        )
        names = (
            "google-chrome",
            "google-chrome-beta",
            "google-chrome-unstable",
            "google-chrome-for-testing",
            "chromium",
        )
    return [base / name for name in names if (base / name).is_dir()]


def _chrome_directory(stage: Path) -> Path:
    if previous := registered_directory(stage):
        return previous
    found = chrome_directories()
    # A test browser beside ordinary Chrome (Chrome for Testing, Chromium) is common and is not
    # the one a person signs in with. The command names the browser it chose.
    if len(found) == 1 or (found and found[0].name.lower() in {"chrome", "google-chrome"}):
        return found[0]
    reason = "No standard Chrome data directory found."
    if found:
        reason = "Several Chrome data directories found:\n" + "\n".join(str(path) for path in found)
    raise ValueError(
        f"{reason}\nIn the intended browser, open chrome://version. "
        "Pass the parent of Profile Path with --chrome-user-data-dir."
    )


def predates_keepalive(manifest: Path) -> bool:
    try:
        metadata = json.loads(manifest.read_bytes())
        return isinstance(metadata, dict) and metadata.get("version") in ("1.0.0", "1.1.0")
    except (OSError, ValueError):
        return False


def _extension_assets(
    extension: Path, host: str, *, any_site: bool
) -> tuple[dict[Path, bytes], str]:
    assets = {
        extension / item.name: item.read_bytes()
        for item in EXTENSION_ASSETS.iterdir()
        if item.is_file()
    }
    assets[extension / "binding.json"] = json.dumps({"host": host}).encode()
    manifest = extension / "manifest.json"
    metadata = json.loads(assets[manifest])
    if any_site:
        metadata["host_permissions"] = metadata.pop("optional_host_permissions")
        assets[manifest] = json.dumps(metadata).encode()
    # Include every shipped byte, including the manifest and imported worker modules.
    build = _digest(json.dumps(sorted((p.name, _digest(b)) for p, b in assets.items())).encode())
    worker = extension / metadata["background"]["service_worker"]
    assets[worker] = assets[worker].replace(b"'HEARTH_STAGED_BUILD'", repr(build).encode())
    assets[manifest] = json.dumps(metadata | {"version_name": build}).encode()
    return assets, build


@contextmanager
def _locked_stage(stage: Path) -> Iterator[None]:
    _safe(stage, directory=True)
    with directory_lock(stage):
        yield


def _store_host(native_dir: Path) -> str:
    """The launcher the store copy's native host names in this Chrome; empty if none."""
    manifest = native_dir / f"{STORE_HOST_NAME}.json"
    if not manifest.exists() and not manifest.is_symlink():
        return ""
    _safe(manifest)
    try:
        value = json.loads(manifest.read_bytes())
    except ValueError:
        return ""
    path = value.get("path") if isinstance(value, dict) else None
    return path if isinstance(path, str) else ""


def _remove_store_host(native_dir: Path, launcher: Path) -> None:
    if _store_host(native_dir) == str(launcher):
        (native_dir / f"{STORE_HOST_NAME}.json").unlink(missing_ok=True)


def _register_store_host(native_dir: Path, launcher: Path, store_id: str) -> None:
    """One name for every Hearth home on this computer, so the last install wins. It is
    kept out of the installation journal, which refuses a file another home rewrote."""
    if not store_id:
        _remove_store_host(native_dir, launcher)
        return
    manifest = native_dir / f"{STORE_HOST_NAME}.json"
    if manifest.exists() or manifest.is_symlink():
        _safe(manifest)
    _write(manifest, _host_manifest(STORE_HOST_NAME, launcher, store_id))


def _host_manifest(host: str, launcher: Path, extension_id: str) -> bytes:
    return json.dumps(
        {
            "name": host,
            "description": "Hearth connected browser relay",
            "path": str(launcher),
            "type": "stdio",
            "allowed_origins": [f"chrome-extension://{extension_id}/"],
        }
    ).encode()


def other_store_host(paths: DaemonPaths) -> str:
    """The launcher of another Hearth home that the store copy reaches instead of this one."""
    stage = stage_path(paths)
    directory = registered_directory(stage)
    if directory is None:
        return ""
    launcher = _store_host(directory / "NativeMessagingHosts")
    return "" if launcher == str(stage / "native-host") else launcher


def install(
    paths: DaemonPaths,
    chrome_user_data_dir: Path | None = None,
    *,
    any_site: bool | None = None,
    store_id: str | None = None,
) -> Path:
    if sys.platform not in {"darwin", "linux"}:
        raise ValueError("The connected browser needs macOS or Linux; Windows is not supported.")
    stage = stage_path(paths)
    stage.mkdir(parents=True, mode=0o700, exist_ok=True)
    with _locked_stage(stage):
        if any_site is None:
            any_site = Settings().connected_any_site.enabled
        if store_id is None:
            store_id = protocol.STORE_EXTENSION_ID
        previous = registered_directory(stage)
        extension = _stage(paths, stage, chrome_user_data_dir, any_site=any_site, store_id=store_id)
        current = registered_directory(stage)
        if previous and previous != current:
            _remove_store_host(previous / "NativeMessagingHosts", stage / "native-host")
        return extension


def _stage(
    paths: DaemonPaths,
    stage: Path,
    chrome_user_data_dir: Path | None,
    *,
    any_site: bool,
    store_id: str,
) -> Path:
    if chrome_user_data_dir is None:
        chrome_user_data_dir = _chrome_directory(stage)
    chrome_user_data_dir = chrome_user_data_dir.expanduser().absolute()
    _safe(chrome_user_data_dir, directory=True)
    extension = extension_dir(stage)
    native_dir = chrome_user_data_dir / "NativeMessagingHosts"
    for directory in (extension, native_dir):
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        _safe(directory, directory=True)
    host = f"com.hearth.reader_{stage.name}"
    launcher = stage / "native-host"
    manifest_path = native_dir / f"{host}.json"
    record_path = stage / "installation.json"
    previous: dict[str, list[str]] = {}
    if record_path.exists():
        _safe(record_path)
        previous = json.loads(record_path.read_text(encoding="utf-8"))
    assets, build = _extension_assets(extension, host, any_site=any_site)
    command = [
        sys.executable,
        "-P",  # Chrome may have been started in an untrusted working directory.
        "-m",
        "hearth.connected_browser.native",
        "--socket",
        str(paths.socket),
        *(["--store-id", store_id] if store_id else []),
    ]
    assets[launcher] = (
        f"#!/bin/sh\nexport HEARTH_HOME={shlex.quote(str(paths.home))}\n"
        + 'cd "$HEARTH_HOME" || exit 1\n'
        + "exec "
        + shlex.join(command)
        + ' "$@"\n'
    ).encode()
    assets[manifest_path] = _host_manifest(host, launcher, EXTENSION_ID)
    _publish(assets, extension, launcher, record_path, previous, build)
    _register_store_host(native_dir, launcher, store_id)
    return extension


def _publish(
    assets: dict[Path, bytes],
    extension: Path,
    launcher: Path,
    record: Path,
    previous: dict[str, list[str]],
    build: str,
) -> None:
    marker = extension.parent / "build"
    intended = {str(p): [_digest(body)] for p, body in assets.items()}
    intended[str(marker)] = [_digest(build.encode())]
    # Retire only files in the old inventory under this extension directory. Keep
    # them in the journal until deletion so a retry can finish an interrupted rename.
    retired = {
        p: hashes
        for p, hashes in previous.items()
        if Path(p).parent == extension and p not in intended
    }
    pending = retired | {
        p: list(dict.fromkeys([*previous.get(p, []), *hashes])) for p, hashes in intended.items()
    }
    for name, hashes in pending.items():
        path = Path(name)
        if path.exists() or path.is_symlink():
            _safe(path)
            if _digest(path.read_bytes()) not in hashes:
                raise ValueError(
                    "An installation file was modified; refusing to replace or remove it"
                )
    # A disconnected 1.1 worker cannot report its version. Preserve the migration
    # hint through repeated installs until a capable worker checks in.
    manifest = extension / "manifest.json"
    if str(manifest) in previous and manifest.is_file() and predates_keepalive(manifest):
        _write(extension.parent / "before-keepalive", b"1")
    _write(record, json.dumps(pending).encode())
    marker.unlink(missing_ok=True)
    for path, body in assets.items():
        _write(path, body, 0o700 if path == launcher else 0o600)
    for name in retired:
        Path(name).unlink(missing_ok=True)
    _write(marker, build.encode())
    _write(record, json.dumps(intended).encode())


def uninstall(paths: DaemonPaths) -> None:
    stage = stage_path(paths)
    if stage.exists():
        with _locked_stage(stage):
            _uninstall(stage)


def _uninstall(stage: Path) -> None:
    record_path = stage / "installation.json"
    if not record_path.exists():
        return
    _safe(record_path)
    record: dict[str, list[str]] = json.loads(record_path.read_text(encoding="utf-8"))
    for name, hashes in record.items():
        path = Path(name)
        if path.exists() or path.is_symlink():
            _safe(path)
            if _digest(path.read_bytes()) not in hashes:
                raise ValueError("An installation file was modified; refusing to remove it")
    if directory := registered_directory(stage):
        _remove_store_host(directory / "NativeMessagingHosts", stage / "native-host")
    for name in record:
        Path(name).unlink(missing_ok=True)
    (stage / "reload-requested").unlink(missing_ok=True)
    (stage / "profile-state").unlink(missing_ok=True)
    (stage / "before-keepalive").unlink(missing_ok=True)
    record_path.unlink()
