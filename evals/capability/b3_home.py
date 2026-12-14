"""One clean bench home, restored before every hearth run."""

import json
import os
import shutil
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from evals.capability.containers import SEARXNG_URL
from evals.capability.invalid import StopPass
from evals.capability.isolation import external
from psutil import pid_exists

from hearth.config.daemon_paths import paths
from hearth.config.private_files import private_directory, write_private_text
from hearth.setup.config import ConfigFile

# cache.db and passes.json are the state a previous hearth run would leave behind.
_DIRTY = ("cache.db", "passes.json")

SEARCH_CONFIG = f"""[mcp]
tools = "core"
[fallback.firecrawl]
enabled = false
[search]
min_interval_s = 21
searxng_url = "{SEARXNG_URL}"
[unlock]
notify = false
"""


def snapshot_clean(home: Path, dest: Path) -> None:
    """Copy the bench home once, after setup and before any scored run."""
    if dest.exists():
        raise ValueError("clean home snapshot already exists")
    dirty = [name for name in _DIRTY if (home / name).exists()]
    if dirty:
        raise ValueError("clean home snapshot refuses an existing cache or passes file")
    shutil.copytree(home, dest, symlinks=True)


def restore_clean(
    home: Path, snapshot: Path, stop: Callable[[Path], None], searxng_url: str = ""
) -> None:
    """Stop the bench daemon, then replace the home with the clean snapshot."""
    if not snapshot.is_dir():
        raise ValueError("missing clean home snapshot")
    if registered := os.environ.get("CAPBENCH_CHROME_HOME"):
        setup, work = external(Path(registered)), external(home)
        if setup.is_relative_to(work) or work.is_relative_to(setup):
            raise StopPass("keep the registered Chrome home separate from runner homes")
    stop(home)
    if home.exists():
        shutil.rmtree(home)
    shutil.copytree(snapshot, home, symlinks=True)
    if searxng_url:
        config = ConfigFile.read(home / "config.toml")
        doc = config.toml()
        doc["search"]["searxng_url"] = searxng_url
        config.write(doc.as_string().encode())


def _reserve_alias(alias: Path, target: Path) -> Path:
    info = private_directory(alias.parent).lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise StopPass("the registered socket directory must be private")
    marker = alias.with_suffix(".capbench")
    # A killed runner can leave a dangling link. Never replace a listener or an unknown link.
    if alias.is_symlink() and not alias.exists() and marker.is_file():
        previous = json.loads(marker.read_bytes())
        if previous["target"] == str(alias.readlink()) and not pid_exists(previous["pid"]):
            alias.unlink()
    if os.path.lexists(alias):
        raise StopPass("registered Chrome socket already in use, refusing to replace it")
    write_private_text(marker, json.dumps({"target": str(target), "pid": os.getpid()}))
    try:
        alias.symlink_to(target)
    except FileExistsError:
        raise StopPass("registered Chrome socket already in use, refusing to replace it") from None
    return marker


@contextmanager
def native_socket(home: Path) -> Iterator[None]:
    """The extension launcher embeds its setup socket. Route it only under the Chrome lock."""
    registered = os.environ.get("CAPBENCH_CHROME_HOME")
    if not registered:
        yield
        return
    layout = paths().model_copy(update={"home": external(Path(registered))})
    target = layout.model_copy(update={"home": external(home)}).socket
    alias = layout.socket
    marker = _reserve_alias(alias, target)
    try:
        yield
    finally:
        if alias.is_symlink() and alias.readlink() == target:
            alias.unlink()
            marker.unlink()
