"""Operator evidence for a disconnected native port. No browsing data or site grants."""

import logging
import socket
from pathlib import Path

import psutil

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import _locked_stage, _write, registered_directory, stage_path

logger = logging.getLogger(__name__)


def chrome_instance(stage: Path) -> str | None:
    """The registered Chrome data root's process lock. Empty means stopped, None unknown."""
    try:
        directory = registered_directory(stage)
        if directory is None:
            return None
        lock = str((directory / "SingletonLock").readlink())
        host, _, pid = lock.rpartition("-")
        if host != socket.gethostname() or not pid.isdecimal():
            return None
        proc = psutil.Process(int(pid))
        if "chrom" not in proc.name().lower():
            return ""
        return f"{pid}@{proc.create_time()}"
    except (FileNotFoundError, psutil.NoSuchProcess):
        return ""
    except (OSError, TypeError, ValueError, psutil.Error):
        return None


def record(reason: str) -> None:
    stage = stage_path(paths())
    try:
        if not stage.is_dir():
            return
        with _locked_stage(stage):
            if reason in {"ready", "install_startup"}:
                (stage / "before-keepalive").unlink(missing_ok=True)
            # Only an observation from this Chrome run describes this instance.
            instance = chrome_instance(stage)
            if instance:
                _write(stage / "profile-state", f"{instance} {reason}".encode())
    except (OSError, ValueError) as exc:
        logger.warning("Cannot record browser state: %s", type(exc).__name__)


def observation(stage: Path, instance: str | None) -> str:
    try:
        value = (stage / "profile-state").read_text(encoding="utf-8")
        return value.removeprefix(f"{instance} ") if value.startswith(f"{instance} ") else ""
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("Cannot inspect browser state: %s", type(exc).__name__)
        return ""
