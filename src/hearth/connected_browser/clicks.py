"""How often the extension clicked a Cloudflare checkbox, and whether the page then opened.

Kept on this computer only, for the owner's own `hearth browser status`: the site's host name,
the time and the result of each click, never the address of a page.
"""

import logging
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from hearth.system.files import open_nofollow

logger = logging.getLogger(__name__)
FILE = "check-clicks.sqlite3"
KEPT_DAYS = 90  # As long as the journal of reads.
KEPT_S = KEPT_DAYS * 86_400


@dataclass(frozen=True, slots=True)
class Click:
    site: str
    at: float
    opened: bool


@dataclass(frozen=True, slots=True)
class Clicks:
    total: int = 0
    opened: int = 0
    last: Click | None = None


def record(path: Path, site: str, *, opened: bool, clock: Callable[[], float] = time.time) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(open_nofollow(path, os.O_RDWR | os.O_CREAT, 0o600))
    now = clock()
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS clicks "
            "(site TEXT NOT NULL, at REAL NOT NULL, opened INTEGER NOT NULL)"
        )
        db.execute("DELETE FROM clicks WHERE at <= ?", (now - KEPT_S,))
        db.execute("INSERT INTO clicks VALUES (?, ?, ?)", (site, now, int(opened)))


def counted(path: Path, clock: Callable[[], float] = time.time) -> Clicks:
    """The clicks of the kept time. Looking creates no file."""
    if not path.exists():
        return Clicks()
    if path.is_symlink():
        raise OSError("Refusing a linked click count")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute(
            "SELECT site, at, opened FROM clicks WHERE at > ? ORDER BY at", (clock() - KEPT_S,)
        ).fetchall()
    found = [Click(site, at, bool(opened)) for site, at, opened in rows]
    return Clicks(len(found), sum(click.opened for click in found), found[-1] if found else None)


def line(path: Path, *, enabled: bool) -> str:
    """What the status says; nothing when clicking is off and never happened."""
    said = f"Cloudflare checkboxes clicked in the last {KEPT_DAYS} days: "
    try:
        clicks = counted(path)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Cannot read the click count: %s", type(exc).__name__)
        return said + "unknown."
    if clicks.last is None:
        return said + "none." if enabled else ""
    when = datetime.fromtimestamp(clicks.last.at).astimezone().strftime("%Y-%m-%d %H:%M")
    result = "opened" if clicks.last.opened else "did not open"
    return (
        f"{said}{clicks.total}. The page opened after {clicks.opened}. "
        f"Last: {clicks.last.site}, {when}, {result}."
    )
