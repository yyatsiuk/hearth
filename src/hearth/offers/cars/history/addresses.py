"""Remember only admitted public addresses where a parser saw the subject VIN.

The small address book is a discovery hint. Every result requires a new public read.
"""

import logging
import sqlite3
from collections.abc import Iterable
from contextlib import closing

from hearth.config import hearth_home
from hearth.config.private_database import private_database
from hearth.config.private_files import private_directory
from hearth.offers.cars.contracts import Provider, ReadTarget, Row
from hearth.offers.cars.vin import join_vin

_LOG = logging.getLogger(__name__)
PUBLIC_SOURCES = frozenset(
    {
        "autotrader",
        "truecar",
        "autolist",
        "cars_com",
        "autotempest",
        "cargurus",
        "iseecars",
        "carsforsale",
        "carmax",
        "carvana",
        "lithia",
        "autonation",
        "hemmings",
        "craigslist",
        "bat",
        "cars_bids",
        "classic",
        "autoauctionhistory",
        "bidcars",
        "copart",
        "iaa",
        "statvin",
        "bidfax",
        "bidhistory",
        "salvagesale",
        "salvagebid",
        "abetter",
    }
)


def known(vin: str, providers: dict[str, Provider]) -> tuple[ReadTarget, ...]:
    path = hearth_home() / "cars" / "history-addresses.sqlite"
    if not join_vin(vin) or not path.is_file():
        return ()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            result = db.execute(
                "SELECT source,url FROM pages WHERE vin=? ORDER BY seen DESC,url LIMIT 4", (vin,)
            ).fetchall()
        return tuple(
            ReadTarget(source=k, url=u, role="detail")
            for k, u in result
            if k in PUBLIC_SOURCES and k in providers and providers[k].matches(u)
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        _LOG.info("Public VIN address lookup failed (%s)", type(exc).__name__)
        return ()


def remember(rows: Iterable[Row], providers: dict[str, Provider]) -> None:
    addresses = []
    for r in rows:
        vins = {str(c.value) for c in r.claims if c.field == "vin"}
        if len(vins) != 1 or not (vin := join_vin(vins.pop())):
            continue
        for ref in r.refs:
            if ref.source in PUBLIC_SOURCES and providers[ref.source].matches(ref.url):
                addresses.append((vin, ref.source, ref.url, ref.read_at.timestamp()))
    if not addresses:
        return
    path = hearth_home() / "cars" / "history-addresses.sqlite"
    try:
        private_directory(path.parent)
        with closing(sqlite3.connect(private_database(path))) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS pages(vin TEXT,source TEXT,url TEXT,seen REAL,"
                "PRIMARY KEY(vin,source,url))"
            )
            db.executemany(
                "INSERT INTO pages VALUES(?,?,?,?) ON CONFLICT(vin,source,url) "
                "DO UPDATE SET seen=max(seen,excluded.seen)",
                addresses,
            )
            db.execute(
                "DELETE FROM pages WHERE rowid IN "
                "(SELECT rowid FROM pages ORDER BY seen DESC LIMIT -1 OFFSET 2000)"
            )
    except (OSError, sqlite3.Error) as exc:
        _LOG.info("Public VIN addresses were not saved (%s)", type(exc).__name__)


def listing_lookup(vin: str) -> str | None:
    if join_vin(vin):
        return f"https://www.truecar.com/used-cars-for-sale/listing/{vin}/"
    return None
