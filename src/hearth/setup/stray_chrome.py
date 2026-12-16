"""Read-only inventory of abandoned reader/test profiles for hearth doctor."""

import re
import sys
import tempfile
from pathlib import Path

import psutil

from hearth.daemon.processes import OwnedProcess, find_processes, owner_alive, profile_owner
from hearth.system.processes import orphaned, user_name


def _profile_kind(profile: Path) -> bool:
    return (
        profile.name.startswith("hearth-") and profile.parent.name == "chrome"
    ) or profile.name.startswith("playwright_chromiumdev_profile-")


def _test_root(profile: Path) -> Path | None:
    temp_roots = {Path(tempfile.gettempdir()).resolve()}
    if sys.platform != "win32":
        temp_roots.add(Path("/tmp").resolve())  # noqa: S108
    user = user_name()
    for ancestor in profile.parents:
        if ancestor.parent in temp_roots and ancestor.name.startswith("ht-run-"):
            return ancestor
        if (
            ancestor.parent.name == f"pytest-of-{user}"
            and ancestor.parent.parent in temp_roots
            and re.fullmatch(r"pytest-\d+", ancestor.name)
        ):
            return ancestor
    return None


def stray(item: OwnedProcess, chrome_root: Path) -> bool:
    profile = item.directory
    if item.kind != "Chrome" or not _profile_kind(profile):
        return False
    test_root = _test_root(profile)
    if not test_root and not (
        profile.parent == chrome_root
        or (profile.parent.parent == chrome_root and profile.parent.name.startswith("hearthd-"))
    ):
        return False
    owner = profile_owner(profile)
    if owner is None and test_root:
        owner = profile_owner(test_root)
    if owner is not None:
        return not owner_alive(owner, item.process)
    # Old runs may already have deleted the profile and its marker. Keep ambiguous
    # live directories and children of active launchers out of the suggested kill command.
    return not profile.exists() and orphaned(item.process)


def stray_pids(chrome_root: Path, custom_executable: Path | None = None) -> tuple[int, ...]:
    result = []
    for item in find_processes(
        "--user-data-dir=.*(hearth-|hearthd-|ht-run-|pytest-of-)", custom_executable
    ):
        try:
            if stray(item, chrome_root):
                result.append(item.process.pid)
        except psutil.NoSuchProcess:
            continue
    return tuple(sorted(result))
