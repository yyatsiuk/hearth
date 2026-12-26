"""Is a text body a delimited table, whatever media type its server gave it?

OECD's SDMX API answers CSV as application/vnd.sdmx.data+csv, which was saved as binary
(2026-11-30 statistics run); other services answer text/plain or a generic binary type.
"""

import csv
import io
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace

SAMPLE_CHARS = 64 * 1024
_RECORDS = 200
# Rows above the header (titles, notes, blank lines) that a table may carry.
_TITLE_ROWS = 16
_CSV_TYPES = frozenset(
    {
        "text/csv",
        "text/x-csv",
        "text/comma-separated-values",
        "application/csv",
        "application/x-csv",
    }
)
_TSV_TYPES = frozenset({"text/tab-separated-values", "text/tsv", "text/x-tsv"})
# The media types that name CSV or TSV; the download route (read.py) and the inline route
# (direct/resources.py) both take their tables from this one list. `+csv` types
# (application/vnd.sdmx.data+csv) are matched by `delimited_type`.
DECLARED_TYPES = _CSV_TYPES | _TSV_TYPES
_FILENAME = re.compile(r"""filename\*?=[^;]*?\.(?:csv|tsv)["']?\s*(?:;|$)""", re.I)
_TSV_FILENAME = re.compile(r"""filename\*?=[^;]*?\.tsv["']?\s*(?:;|$)""", re.I)
_TSV_SUFFIXES = (".tsv", ".tsv.gz")
_DATA_SUFFIXES = (".csv", ".tsv", ".xlsx", ".csv.gz", ".tsv.gz")
_DATA_FILENAME = re.compile(
    r"""filename\*?=[^;]*?\.(?:csv|tsv|xlsx)(?:\.gz)?["']?\s*(?:;|$)""", re.I
)
# Media types a data file arrives under besides the ones that name CSV or TSV.
_GENERIC_TYPES = frozenset(
    {
        "",
        "text/plain",
        "application/octet-stream",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/zip",
        "application/x-zip",
        "application/x-zip-compressed",
        "application/gzip",
        "application/x-gzip",
        # Generic download labels. The Labor Department serves its 66.2 MB childcare archive
        # as binary/octet-stream (2026-11-30); the first bytes still decide the cap (read.py).
        "binary/octet-stream",
        "application/binary",
        "application/download",
        "application/x-download",
        "application/force-download",
    }
)


def delimited_type(mime: str) -> bool:
    """A media type, parameters removed and lower case, that names CSV or TSV."""
    return mime in DECLARED_TYPES or mime.endswith("+csv")


def table_type(mime: str) -> bool:
    """A media type a data file is read under: one that names CSV or TSV, or a generic one."""
    return mime in _GENERIC_TYPES or delimited_type(mime)


def names_data_file(content_type: str, disposition: str, path: str) -> bool:
    """A response that says it is a data file, at an address that may not: a portal's
    `.../items/ID/csv` redirects to storage and names the file in a header."""
    mime = content_type.partition(";")[0].strip().lower()
    return table_type(mime) and (
        delimited_type(mime)
        or bool(_DATA_FILENAME.search(disposition))
        or path.lower().endswith(_DATA_SUFFIXES)
    )


def declared(content_type: str, disposition: str = "") -> bool:
    """The server says this is CSV or TSV: its media type or an attachment name says so."""
    mime = content_type.partition(";")[0].strip().lower()
    return delimited_type(mime) or bool(_FILENAME.search(disposition))


@dataclass(frozen=True, slots=True)
class Declared:
    """What the server or the address says about how a delimited file is laid out.

    `delimiter` is a tab for a declared TSV and empty when nothing says, so the scan sniffs.
    `header` is False when the media type says `header=absent` (RFC 4180, section 3): the
    first record is data and the columns are named by position.
    """

    delimiter: str = ""
    header: bool = True

    def meta(self) -> dict[str, str]:
        """The part of this a stored reading keeps beside its text."""
        found = {"delimited_tab": "true"} if self.delimiter == "\t" else {}
        return found if self.header else {**found, "delimited_header": "absent"}

    def named(self, name: str) -> "Declared":
        """The same, with a tab when nothing declared one and the file's own name says TSV."""
        if not self.delimiter and name.lower().endswith(_TSV_SUFFIXES):
            return replace(self, delimiter="\t")
        return self

    @classmethod
    def of(cls, meta: Mapping[str, str]) -> "Declared":
        return cls(
            "\t" if meta.get("delimited_tab") == "true" else "",
            meta.get("delimited_header") != "absent",
        )


# Nothing declared: sniff the delimiter, and the first header-like row is the header.
PLAIN = Declared()


def declaration(content_type: str, disposition: str = "", path: str = "") -> Declared:
    """The layout a media type (with its parameters), an attachment name or an address declares."""
    mime, _, rest = content_type.partition(";")
    mime = mime.strip().lower()
    tab = (
        mime in _TSV_TYPES
        or bool(_TSV_FILENAME.search(disposition))
        or path.lower().endswith(_TSV_SUFFIXES)
    )
    parameters = {
        key.strip().lower(): value.strip().strip('"').strip().lower()
        for key, _, value in (part.partition("=") for part in rest.split(";"))
    }
    # `header` is a parameter of the CSV media types; another type cannot say it.
    absent = delimited_type(mime) and parameters.get("header") == "absent"
    return Declared("\t" if tab else "", not absent)


def _records(sample: str, delimiter: str, cut: bool) -> list[list[str]]:
    reader = csv.reader(io.StringIO(sample), delimiter=delimiter)
    try:
        records = [row for _, row in zip(range(_RECORDS + 1), reader, strict=False)]
    except csv.Error:
        return []
    # A record cut by the sample's end is not evidence either way.
    if cut or len(records) > _RECORDS:
        records = records[:-1]
    return [row for row in records if any(cell.strip() for cell in row)]


def _consistent(records: list[list[str]], minimum: int, *, header: bool = True) -> int:
    """The table's width when most records share it, else 0."""
    widths = Counter(len(row) for row in records if len(row) >= minimum)
    if not widths:
        return 0
    width, count = widths.most_common(1)[0]
    start = next(i for i, row in enumerate(records) if len(row) == width)
    body = records[start:]
    if start > _TITLE_ROWS or count < 2 or count < 0.9 * len(body):
        return 0
    # A header names its columns in short labels; a log line's message is long prose. A file
    # that declares no header has data in its first record: `0,0,0,0` is a row.
    first = records[start]
    if header and (max(len(cell) for cell in first) > 120 or len(set(first)) < width // 2):
        return 0
    return width


def holds(sample: str, delimiter: str, *, cut: bool, header: bool = True) -> bool:
    """Whether most records of the sample split into one width of two or more at `delimiter`."""
    return _consistent(_records(sample, delimiter, cut), 2, header=header) > 0


def delimited(text: str, *, declared_csv: bool, header: bool = True) -> bool:
    """A table of at least two columns (three when the server did not call it CSV).

    An HTML page or a JSON document is never a table. A log whose lines hold a varying
    number of commas fails the consistent-width test; a two-column log line
    ("12:00:01,123 INFO ...") is not taken for CSV unless the server says it is.
    """
    sample = text[:SAMPLE_CHARS]
    head = sample.lstrip()[:1]
    if not head or head in "<{[" or "\x00" in sample:
        return False
    cut = len(text) > len(sample)
    minimum = 2 if declared_csv else 3
    return any(
        _consistent(_records(sample, delimiter, cut), minimum, header=header)
        for delimiter in ",\t;|"
    )
