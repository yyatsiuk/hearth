"""Publish a completed stage and coordinate reloads between connected reads."""

import logging
import re
from pathlib import Path

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import _write, stage_path
from hearth.connected_browser.protocol import BUILD_PATTERN, BuildReport
from hearth.models import BlockInfo

logger = logging.getLogger(__name__)
FILTER_UPDATE_BLOCK = BlockInfo(
    kind="connected_extension_update",
    evidence="Chrome is running an older extension.",
    suggestion=(
        "Run hearth browser install. The connected profile reloads automatically. If this "
        "message remains, click Reload on the Hearth card in chrome://extensions, then retry."
    ),
)
FILTER_UPDATE = f"{FILTER_UPDATE_BLOCK.evidence} {FILTER_UPDATE_BLOCK.suggestion}"
UNCONFIRMED = (
    "Chrome has not confirmed the staged extension build. Hearth requests one reload per build. "
    "If this persists, check the loaded folder and errors on the Hearth card in chrome://extensions."
)


def _read(path: Path) -> str | None:
    try:
        with path.open("rb") as source:
            value = source.read(65).decode("ascii", errors="replace")
    except FileNotFoundError:
        return None
    return value if re.fullmatch(BUILD_PATTERN, value) else None


def staged_build() -> str | None:
    try:
        return _read(stage_path(paths()) / "build")
    except OSError as exc:
        logger.warning("Cannot read the staged browser build: %s", type(exc).__name__)
        return None


class ExtensionUpdate:
    def __init__(self) -> None:
        self.report: BuildReport | None = None
        self.reloading = False

    @property
    def needs_resource_filter(self) -> bool:
        return self.report is not None and not self.report.resource_filter

    def observe(self, report: BuildReport) -> None:
        if self.report is not None:
            return
        self.report = report
        receipt = stage_path(paths()) / "reload-requested"
        try:
            if report.running == report.manifest == _read(receipt):
                receipt.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Cannot confirm the staged browser build: %s", type(exc).__name__)

    def next_build(self) -> str | None:
        """Called only between reads. Reserve the connection before returning the command."""
        if not self.report or self.reloading:
            return None
        stage = stage_path(paths())
        try:
            target = _read(stage / "build")
            if (
                not target
                or self.report.running == self.report.manifest == target
                or target == self.report.attempted
            ):
                return None
            # Status must remain informative even if Chrome rejects the manifest and
            # never starts another worker. The profile owns the once-per-build guard.
            _write(stage / "reload-requested", target.encode())
            self.reloading = True
            return target
        except (OSError, ValueError) as exc:
            logger.warning(
                "Cannot inspect or record the staged browser build: %s", type(exc).__name__
            )
        return None


def unconfirmed(stage: Path) -> bool:
    try:
        requested = _read(stage / "reload-requested")
        return requested is not None and requested == _read(stage / "build")
    except OSError:
        return True
