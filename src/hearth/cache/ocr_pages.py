"""Recognised pages of scanned PDFs, kept so that a later read goes on from where one stopped.

One file a page, under the hash of the PDF's bytes, in the home's cache folder, for a week and
up to 100 MB; `hearth cache clear` removes them. Pages of a download made by a signed-in browser
and of a `no-store` response (RFC 9111 section 5.2.2.5) are not kept.
"""

import hashlib
import json
import logging
import os
import time
from pathlib import Path

from hearth.config import paths
from hearth.config.private_files import private_directory, private_file_opener
from hearth.system.files import remove_tree, replace

_KEEP_S = 7 * 86_400
_KEEP_BYTES = 100_000_000
UNKEPT = "pdf_pages_unkept"  # In a reading's meta: no view of this file may keep its pages.
logger = logging.getLogger(__name__)


def _root() -> Path:
    return paths().home / "cache" / "ocr"


def directory_for(body: bytes) -> Path:
    return _root() / hashlib.sha256(body).hexdigest()


def load(directory: Path, name: str) -> object:
    """What was saved under the name, or None."""
    try:
        return json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # Not kept, or not readable: recognise it again.


def save(directory: Path, name: str, page: object) -> None:
    try:
        private_directory(directory)
        partial = directory / f"{name}.{os.getpid()}.tmp"
        with open(partial, "w", encoding="utf-8", opener=private_file_opener) as output:
            json.dump(page, output, ensure_ascii=False)
        replace(partial, directory / f"{name}.json")
    except OSError as exc:
        logger.warning("Could not keep a recognised page: %s", type(exc).__name__)


def prune() -> None:
    """Drop files past their week, then the oldest beyond the size limit."""
    try:
        kept: list[tuple[float, int, Path]] = []
        for directory in _root().iterdir():
            stats = [entry.stat() for entry in directory.iterdir()]
            newest = max((s.st_mtime for s in stats), default=0.0)
            kept.append((newest, sum(s.st_size for s in stats), directory))
        total = 0
        for newest, size, directory in sorted(kept, reverse=True):
            total += size
            if time.time() - newest > _KEEP_S or total > _KEEP_BYTES:
                remove_tree(directory)
    except OSError as exc:
        logger.warning("Could not prune recognised pages: %s", type(exc).__name__)


def clear() -> None:
    folder = _root()
    if folder.is_dir() and not folder.is_symlink():
        remove_tree(folder)
