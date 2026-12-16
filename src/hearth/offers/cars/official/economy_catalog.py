"""Read matching configurations from EPA's public model catalog in one source read."""

import csv
import io
import json
import os
import re
import zipfile
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget
from hearth.offers.cars.official.common import matches_model
from hearth.system.files import open_nofollow

CATALOG = "https://www.fueleconomy.gov/feg/epadata/vehicles.csv.zip"
_MAX_BYTES = 64 * 1024 * 1024
_COLUMNS = (
    "id",
    "year",
    "make",
    "model",
    "baseModel",
    "displ",
    "cylinders",
    "drive",
    "trany",
    "fuelType1",
    "fuelType2",
    "atvType",
    "city08",
    "highway08",
    "comb08",
    "cityA08",
    "highwayA08",
    "combA08",
    "combE",
)


class CatalogTarget(ReadTarget):
    observations: tuple[Claim, ...] = ()


def catalog_target(observations: tuple[Claim, ...] = ()) -> CatalogTarget:
    return CatalogTarget(source="epa", url=CATALOG, role="record", observations=observations)


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", text.casefold()))


def _model(q: CarQuery, record: dict[str, str]) -> bool:
    year, make = record.get("year", ""), record.get("make", "")
    name, base = record.get("model", ""), record.get("baseModel", "")
    if not (year.isascii() and year.isdecimal() and name and make):
        return False
    variants = {_words(name), _words(base)}
    if (words := _words(name)) and words[-1] in {"awd", "fwd", "rwd", "4wd", "2wd"}:
        variants.add(words[:-1])
    if q.model and _words(q.model) in variants:
        return matches_model(q.model_copy(update={"model": None}), year, make, name)
    return matches_model(q, year, make, name)


def _trim(requested: str, record: dict[str, str]) -> bool:
    if size := re.fullmatch(r"(\d{1,2}(?:\.\d+)?)\s*L", requested, re.I):
        offered = record.get("displ", "")
        return bool(
            re.fullmatch(r"\d{1,2}(?:\.\d+)?", offered)
            and Decimal(size[1]).quantize(Decimal(offered)) == Decimal(offered)
        )
    # EPA groups trims with slashes (e.g. LE/SE) and appends drive to model names.
    available = _words(record.get("model", ""))
    return any(
        words and any(available[i : i + len(words)] == words for i in range(len(available)))
        for choice in requested.split("/")
        if (words := _words(choice))
    )


def catalog_matches(q: CarQuery, rows: Iterable[dict[str, str]]) -> tuple[dict[str, str], ...]:
    if not (q.years and q.make and q.model):
        return ()
    return tuple(
        record
        for record in rows
        if _model(q, record)
        and (not q.trim or _trim(q.trim, record))
        and re.fullmatch(r"[1-9][0-9]{0,6}", record.get("id", ""))
    )


def catalog_records(doc: Document, q: CarQuery) -> tuple[dict[str, str], ...]:
    data = json.loads(doc.markdown)
    if not isinstance(data, list) or any(
        not isinstance(record, dict)
        or any(key not in _COLUMNS or not isinstance(value, str) for key, value in record.items())
        for record in data
    ):
        raise ValueError("Invalid EPA catalog projection.")
    return catalog_matches(q, data)


def prepare_catalog(doc: Document, q: CarQuery) -> Document:
    """Project the admitted binary locally. Never extract archive members to disk."""
    if not doc.saved_path:
        raise ValueError("EPA catalog file unavailable.")
    with (
        os.fdopen(open_nofollow(Path(doc.saved_path), os.O_RDONLY), "rb") as body,
        zipfile.ZipFile(body) as archive,
    ):
        infos = archive.infolist()
        if (
            len(infos) != 1
            or infos[0].filename != "vehicles.csv"
            or not 0 < infos[0].file_size <= _MAX_BYTES
        ):
            raise ValueError("Unexpected EPA catalog archive.")
        with io.TextIOWrapper(archive.open(infos[0]), encoding="utf-8-sig", newline="") as csv_file:
            records = csv.DictReader(csv_file)
            if not set(_COLUMNS) <= set(records.fieldnames or ()):
                raise ValueError("EPA catalog columns changed.")
            scope = q.model_copy(update={"trim": None})
            matches = catalog_matches(
                scope,
                (
                    {key: record[key] for key in _COLUMNS}
                    for record in records
                    if record["year"] == str(q.years[0] if q.years else None)
                    and record["make"].casefold() == (q.make or "").casefold()
                ),
            )
    return doc.model_copy(
        update={"status": "ok", "markdown": json.dumps(matches), "saved_path": None}
    )
