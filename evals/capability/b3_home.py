"""One clean bench home, restored before every hearth run."""

import shutil
from collections.abc import Callable
from pathlib import Path

from evals.capability.containers import SEARXNG_URL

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


def restore_clean(home: Path, snapshot: Path, stop: Callable[[Path], None]) -> None:
    """Stop the bench daemon, then replace the home with the clean snapshot."""
    if not snapshot.is_dir():
        raise ValueError("missing clean home snapshot")
    stop(home)
    if home.exists():
        shutil.rmtree(home)
    shutil.copytree(snapshot, home, symlinks=True)
