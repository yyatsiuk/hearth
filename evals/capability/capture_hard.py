"""Very hard captures: a PDF's page count before its text, and an XLSX workbook's sheets."""

import importlib
import io
import math
import zipfile
from pathlib import Path
from xml.etree.ElementTree import ParseError

from evals.capability.network import Reject
from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


def pdf_pages(path: Path) -> int:
    """pdfplumber's page count, read from the page tree without extracting any text."""
    pdfplumber = importlib.import_module("pdfplumber")
    errors = importlib.import_module("pdfplumber.utils.exceptions")
    miner = importlib.import_module("pdfminer.pdfparser")
    ps = importlib.import_module("pdfminer.psexceptions")
    try:
        with pdfplumber.open(path) as doc:
            return len(doc.pages)
    except (
        errors.PdfminerException,
        miner.PDFException,
        ps.PSException,
        ValueError,
        KeyError,
        IndexError,
        OverflowError,
    ):
        raise Reject("unreadable PDF") from None


UNREADABLE = (ValueError, KeyError, OSError, zipfile.BadZipFile, ParseError, InvalidFileException)


def sheets(data: bytes) -> list[tuple[str, str]]:
    """Each worksheet's name and state (visible, hidden or veryHidden) in workbook order.

    This is the order pandas counts sheets in, so the first entry is the sheet a hard B3 task
    reads. Chart sheets hold no table and are not listed.
    """
    try:
        book = load_workbook(io.BytesIO(data), read_only=True)
    except (*UNREADABLE, etree.XMLSyntaxError):
        raise Reject("unreadable data file") from None
    try:
        return [(sheet.title, sheet.sheet_state) for sheet in book.worksheets]
    finally:
        book.close()


def later_sheets(data: bytes) -> list[str]:
    """The visible worksheets after the workbook's first, in workbook order."""
    return [name for name, state in sheets(data)[1:] if state == "visible"]


def sheet_tables(data: bytes, names: list[str]) -> dict[str, tuple[list[str], list[list[str]]]]:
    """Named sheets, read in one pass as the hard rule reads the first: row 1 is the header.

    An empty sheet is left out. A missing name rejects the file's frozen locator.
    """
    if not set(names) <= {title for title, _ in sheets(data)}:
        raise Reject("sheet locator missing")
    if not names:
        return {}  # pandas refuses an empty sheet list
    pd = importlib.import_module("pandas")
    try:
        frames = pd.read_excel(
            io.BytesIO(data),
            sheet_name=names,
            engine="openpyxl",
            header=None,
            dtype=str,
            keep_default_na=False,
        )
    except (*UNREADABLE, UnicodeError, etree.XMLSyntaxError):
        raise Reject("unreadable data file") from None
    return {
        name: (list(map(str, frame.iloc[0])), [_cells(r) for r in frame.iloc[1:].values.tolist()])
        for name, frame in frames.items()
        if not frame.empty
    }


def _cells(row: list[object]) -> list[str]:
    # pandas still gave float NaN for two empty cells of an open.canada.ca sheet with dtype=str,
    # and a float cell stopped the draw in unique_columns (2026-12-13).
    return [
        c
        if isinstance(c, str)
        else ""
        if c is None or (isinstance(c, float) and math.isnan(c))
        else str(c)
        for c in row
    ]


def sheet_table(data: bytes, name: str) -> tuple[list[str], list[list[str]]]:
    table = sheet_tables(data, [name]).get(name)
    if table is None:
        raise Reject("empty data file")
    return table
