"""Cheap code identity for restarting a daemon after a local package edit."""

import hashlib
import os
from collections.abc import Iterator

from hearth.config.daemon_paths import package_directory

# The code: the Python files, and the library of a build made for one system (engine/core.py).
_CODE = (".py", ".dylib", ".so", ".dll")


def _sources(directory: str, prefix: str = "") -> Iterator[tuple[str, os.stat_result]]:
    # Path sorts by path components. A depth-first walk of sorted directory entries
    # preserves the old digest even when a directory and a module share a prefix.
    try:
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
    except OSError:
        # As with rglob, skip directories that vanished or cannot be enumerated.
        return
    for entry in ordered:
        name = prefix + entry.name
        try:
            if name.endswith(_CODE):
                yield name, entry.stat()
            directory_entry = entry.is_dir(follow_symlinks=False)
        except OSError:
            # A file replaced mid-update is skipped; the digest still changes, which is
            # what tells a long-lived client the install changed.
            continue
        if directory_entry:
            yield from _sources(entry.path, name + os.sep)


def build_id() -> str:
    digest = hashlib.sha256()
    for name, stat in _sources(str(package_directory())):
        digest.update(f"{name}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
    return digest.hexdigest()[:16]


# The code this process holds, fixed when it starts; `build_id()` follows the files. They
# differ in a client that outlived an update (an MCP server lives as long as its session).
LOADED_BUILD = build_id()
