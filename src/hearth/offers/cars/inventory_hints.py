"""Remember where a returned inventory card can be read again."""

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from time import time

from hearth.config import paths
from hearth.config.private_database import private_database
from hearth.config.private_files import private_directory
from hearth.offers.cars.analysis.evidence import claims, label, model_year
from hearth.offers.cars.analysis.fair_subject import address_keys
from hearth.offers.cars.analysis.listing_view import listing_anchor
from hearth.offers.cars.contracts import CarQuery, ReadTarget, Report, _public_url

log = logging.getLogger(__name__)
_MAX_HINTS = 4096
type _Entry = tuple[str, str, str, str, str, int, str | None, float]


@dataclass(frozen=True, slots=True)
class InventoryHint:
    target: ReadTarget
    make: str
    model: str
    year: int
    zip: str | None


def hint_scope(q: CarQuery, hint: InventoryHint) -> CarQuery:
    """Read a remembered inventory page with the vehicle and place it was found for."""
    return q.model_copy(
        update={
            "make": q.make or hint.make,
            "model": q.model or hint.model,
            "years": q.years or (hint.year, hint.year),
            "zip": q.zip or hint.zip,
        }
    )


def _entries(q: CarQuery, report: Report, now: float) -> list[_Entry]:
    receipts = {(c.source, c.url) for c in report.coverage if c.status in {"ok", "partial"}}
    entries = []
    for row in report.rows:
        make, model, year = label(row, "make"), label(row, "model"), model_year(row)
        if not make or not model or year is None:
            continue
        for link in claims(row, "listing_url"):
            ref = listing_anchor(row, link)
            if ref is None or (ref.source, ref.url) not in receipts:
                continue
            try:
                url = _public_url(str(link.value))
            except ValueError:
                continue
            for key in address_keys(url):
                entries.append((key, ref.source, ref.url, make, model, year, q.zip, now))
    return entries


def _database() -> sqlite3.Connection:
    parent = paths().home
    private_directory(parent)
    return sqlite3.connect(private_database(parent / "car-inventory-hints.sqlite3"), timeout=2)


def remember(q: CarQuery, report: Report) -> Report:
    """Store discovery hints only. Every later verdict reads the public evidence again."""
    now = time()
    rows = _entries(q, report, now)
    if not rows:
        return report
    try:
        with closing(_database()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hints (
                    address TEXT PRIMARY KEY, source TEXT NOT NULL, inventory TEXT NOT NULL,
                    make TEXT NOT NULL, model TEXT NOT NULL, year INTEGER NOT NULL,
                    zip TEXT, observed REAL NOT NULL
                )
                """
            )
            db.executemany("INSERT OR REPLACE INTO hints VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute(
                """
                DELETE FROM hints WHERE address IN (
                    SELECT address FROM hints ORDER BY observed DESC, address LIMIT -1 OFFSET ?
                )
                """,
                (_MAX_HINTS,),
            )
    except (OSError, sqlite3.Error) as exc:
        log.warning("Could not remember public car inventory (%s)", type(exc).__name__)
    return report


def lookup(url: str) -> InventoryHint | None:
    path = paths().home / "car-inventory-hints.sqlite3"
    if not path.is_file():
        return None
    try:
        with closing(_database()) as db:
            for key in address_keys(url):
                row = db.execute(
                    """
                    SELECT source, inventory, make, model, year, zip
                    FROM hints WHERE address = ?
                    """,
                    (key,),
                ).fetchone()
                if row:
                    source, inventory, make, model, year, zip_code = row
                    target = ReadTarget(source=source, url=inventory, role="inventory")
                    return InventoryHint(target, make, model, year, zip_code)
    except (OSError, sqlite3.Error, ValueError) as exc:
        log.warning("Could not look up public car inventory (%s)", type(exc).__name__)
    return None
