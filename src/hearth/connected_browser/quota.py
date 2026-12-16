"""A rolling hour of automatic attempts shared by daemons using this Hearth home."""

import hashlib
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from hearth.system.files import open_nofollow

CEILING = "connected_browser_hourly_limit: automatic read ceiling reached for this origin"
TOTAL_CEILING = "connected_browser_total_limit: automatic read ceiling reached across all origins"
UNAVAILABLE = "connected_browser_limit_unavailable: cannot verify the automatic read ceiling"


def reserve(path: Path, origin: str, limit: int, clock: Callable[[], float] = time.time) -> bool:
    return reserve_attempt(path, origin, limit, None, clock) is None


def reserve_attempt(
    path: Path, origin: str, limit: int, total: int | None, clock: Callable[[], float] = time.time
) -> str | None:
    if limit == 0:
        return CEILING
    if total == 0:
        return TOTAL_CEILING
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(open_nofollow(path, os.O_RDWR | os.O_CREAT, 0o600))
    key = origin_key(origin)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS attempts (origin BLOB NOT NULL, started REAL NOT NULL)"
        )
        now = clock()
        db.execute("DELETE FROM attempts WHERE started <= ?", (now - 3600,))
        if (
            db.execute("SELECT COUNT(*) FROM attempts WHERE origin = ?", (key,)).fetchone()[0]
            >= limit
        ):
            return CEILING
        if total is not None and db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] >= total:
            return TOTAL_CEILING
        db.execute("INSERT INTO attempts VALUES (?, ?)", (key, now))
        return None


def counts(path: Path, clock: Callable[[], float] = time.time) -> dict[bytes, int]:
    """Read one snapshot for status. Looking at an unused allowance creates no ledger."""
    if not path.exists():
        return {}
    if path.is_symlink():
        raise OSError("Refusing linked quota ledger")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        return dict(
            db.execute(
                "SELECT origin, COUNT(*) FROM attempts WHERE started > ? GROUP BY origin",
                (clock() - 3600,),
            )
        )


def origin_key(origin: str) -> bytes:
    return hashlib.sha256(origin.encode()).digest()
