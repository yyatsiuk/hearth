"""Publish an immutable, digest-checked SQLite index after the whole release has validated."""

import fcntl
import hashlib
import logging
import os
import re
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import AwareDatetime, Field

from hearth.models import Frozen
from hearth.offers.cars.official.investigation_archive import records

type Selector = tuple[str, str, int]
type Check = Callable[[], None]
_MAX_DATABASE = 128 * 1024 * 1024


class Release(Frozen):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    fetched_at: AwareDatetime
    stamp: AwareDatetime | None
    tier: str = Field(pattern="^(?:direct|browser)$")


class Action(Frozen):
    action_id: str
    opened_on: str
    closed_on: str | None
    subject: str


def runtime(root: Path) -> Path:
    path = root.parent / "cars" / "investigations"
    for directory in (path.parent, path):
        try:
            mode = directory.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o022:
            raise ValueError("unsafe cars runtime directory")
    return path


def _hash(file: Path, check: Check) -> str:
    digest = hashlib.sha256()
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_DATABASE:
            raise ValueError("index exceeds its size budget")
        while chunk := source.read(1024 * 1024):
            check()
            digest.update(chunk)
    return digest.hexdigest()


def _current(root: Path) -> Path | None:
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(root / "current", flags), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError("invalid index manifest")
            name = file.read(72)
    except FileNotFoundError:
        return None
    if not re.fullmatch(rb"[a-f0-9]{64}\.sqlite", name):
        raise ValueError("invalid index manifest")
    return root / name.decode("ascii")


@contextmanager
def _lock(root: Path, check: Check, *, write: bool) -> Iterator[None]:
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CREAT
    with os.fdopen(os.open(root / "index.lock", flags, 0o600), "r+b") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("unsafe index lock")
        while True:
            check()
            try:
                fcntl.flock(handle, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.02)
        yield


def _read(file: Path, selector: Selector) -> tuple[Release, tuple[Action, ...]]:
    with closing(sqlite3.connect(file.as_uri() + "?immutable=1&mode=ro", uri=True)) as db:
        value = db.execute("SELECT value FROM release").fetchone()
        if not value:
            raise ValueError("index missing release information")
        release = Release.model_validate_json(value[0])
        rows = db.execute(
            "SELECT action, opened, closed, subject FROM cases "
            "WHERE make=? AND model=? AND year=? ORDER BY action LIMIT 2049",
            selector,
        ).fetchall()
    if any(opened is None for _, opened, _, _ in rows):
        raise ValueError("incomplete or contradictory investigation records for this model year")
    if len(rows) > 2048:
        raise ValueError("investigation result exceeds projection budget")
    return release, tuple(
        Action(action_id=a, opened_on=b, closed_on=c, subject=d) for a, b, c, d in rows
    )


def _validated(
    root: Path, selector: Selector, check: Check
) -> tuple[Path, Release, tuple[Action, ...]] | None:
    try:
        path = _current(root)
        if path is None:
            return None
        if _hash(path, check) != path.stem:
            raise ValueError("index digest mismatch")
        release, actions = _read(path, selector)
        return path, release, actions
    except (FileNotFoundError, ValueError, sqlite3.DatabaseError) as exc:
        # A full publisher refresh can repair a truncated pointer or database.
        logging.getLogger(__name__).info(
            "Retained investigation index unusable (%s)", type(exc).__name__
        )
        return None


def load(root: Path, selector: Selector, check: Check) -> tuple[Release, tuple[Action, ...]] | None:
    if not root.is_dir():
        return None
    with _lock(root, check, write=False):
        hit = _validated(root, selector, check)
        return (hit[1], hit[2]) if hit else None


def _index(file: Path, release: Release, data: bytes, check: Check) -> None:
    with closing(sqlite3.connect(file)) as db, db:
        db.execute("PRAGMA max_page_count=32768")
        db.execute("CREATE TABLE release (value TEXT NOT NULL)")
        db.execute("INSERT INTO release VALUES (?)", (release.model_dump_json(),))
        db.execute(
            "CREATE TABLE cases (make TEXT, model TEXT, year INTEGER, action TEXT, "
            "opened TEXT, closed TEXT, subject TEXT, "
            "PRIMARY KEY(make, model, year, action)) WITHOUT ROWID"
        )
        # Components repeat cases. Contradictory evidence invalidates only the affected selector.
        db.executemany(
            "INSERT INTO cases VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(make, model, year, action) "
            "DO UPDATE SET opened=NULL WHERE (cases.opened, cases.closed, cases.subject) IS NOT "
            "(excluded.opened, excluded.closed, excluded.subject)",
            records(data, check),
        )
        if not db.execute("SELECT 1 FROM cases LIMIT 1").fetchone():
            raise ValueError("release contains no model-year records")
        check()


def _sync_dir(root: Path) -> None:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(root: Path, temp: Path, release: Release, check: Check) -> None:
    destination = root / (_hash(temp, check) + ".sqlite")
    with _lock(root, check, write=True):
        current = _validated(root, ("", "", 0), check)
        if current:
            _, prior, _ = current
            if (prior.stamp and (not release.stamp or release.stamp < prior.stamp)) or (
                prior.stamp == release.stamp and release.fetched_at < prior.fetched_at
            ):
                return  # A slower refresh cannot displace a newer validated index.
        with (temp.parent / "pointer").open("w") as pointer:
            pointer.write(destination.name)
            pointer.flush()
            os.fsync(pointer.fileno())
        check()
        temp.replace(destination)
        _sync_dir(root)
        (temp.parent / "pointer").replace(root / "current")
        _sync_dir(root)
        if current and current[0] != destination:
            current[0].unlink(missing_ok=True)


def build(
    root: Path, release: Release, data: bytes, selector: Selector, check: Check
) -> tuple[Action, ...]:
    root.parent.mkdir(mode=0o700, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    hit = load(root, selector, check)
    if hit and hit[0].digest == release.digest and hit[0].stamp == release.stamp:
        return hit[1]  # Freshly saved bytes match the already validated and dated release.
    with tempfile.TemporaryDirectory(prefix=".building-", dir=root) as staging:
        path = Path(staging) / "index.sqlite"
        _index(path, release, data, check)
        _, actions = _read(path, selector)
        _publish(root, path, release, check)
        return actions
