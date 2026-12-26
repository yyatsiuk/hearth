"""How a data file's read failed, in words a caller can act on."""

from hearth.engine.direct import client as direct
from hearth.engine.direct.client import BodyTooLarge
from hearth.engine.direct.inflate import REFUSED
from hearth.engine.table.archive import size_text
from hearth.models import BlockInfo
from hearth.reading.focus import current_focus, table_url
from hearth.request_context import current_job

# A row query streams a data file to disk up to this size. It covers FAOSTAT's 32.4 MiB
# production file with room to grow; the 260.8 MiB trade file stays out: its download alone
# would take most of a read's 30 s (2026-11-30 measurements; docs/DESIGN.md section 8,
# Structured reads).
TRANSFER_LIMIT = 96 * 1024**2

_BROWSER_CAP = "Browser response exceeds size cap"


def refused_download(url: str, status: int | None, error: BodyTooLarge) -> BodyTooLarge:
    """The browser's size error for a data file whose plain request the site refused.

    dol.gov answers hearth's plain request for its 87.4 MB childcare workbook with 403
    "Access Denied", and the browser route carries 5 MiB; the reply said "Check the URL and
    network connection" (2026-11-30). The refusal stands; the reply now says both facts.
    """
    if status is None or not table_url(url) or not str(error).startswith(_BROWSER_CAP):
        return error
    return BodyTooLarge(
        f"{error}. The site refused hearth's plain HTTP request (HTTP {status}), which reads "
        f"data files up to {size_text(TRANSFER_LIMIT)}; the browser route carries "
        f"{size_text(direct.TEXT_CAP)}"
    )


def size_failure(error: str) -> BlockInfo | None:
    """A size refusal on any address is said as one, never as a network failure.

    The UN's 16.2 MiB WPP2024 .csv.gz read in the browser answered `ERROR (network)` with
    "Check the URL and network connection" (2026-11-30 statistics re-run).
    """
    if "exceeds size cap" not in error:
        return None
    return BlockInfo(
        kind="size_limit",
        evidence=error,
        suggestion="The response is larger than this reader carries. Use a smaller file or "
        "another source.",
    )


def table_failure(url: str, error: str) -> BlockInfo | None:
    if not (table_url(url) or error.endswith("(a data file)") or error.startswith("Table ")):
        return None
    if error.startswith(_BROWSER_CAP):
        return BlockInfo(
            kind="size_limit",
            evidence=error,
            suggestion="Read a smaller download of the same data (an extract, a CSV or a "
            "single year) or another source.",
        )
    if error.startswith(("Table exceeds size cap", "Response exceeds size cap")):
        step = "Use a smaller file or a publisher-provided subset."
        if error.startswith("Response exceeds size cap") and current_focus.get() is None:
            step = (
                "For matching rows, pass query with row values and an exact column name."
                if current_job.get() == "batch"
                else "For matching rows, omit save_to and section. Use row values and an "
                "exact column name in query."
            )
        return BlockInfo(kind="size_limit", evidence=error, suggestion=step)
    if error == REFUSED:
        return BlockInfo(
            kind="table_encoding",
            evidence=error,
            suggestion="Use an unencoded CSV or XLSX download.",
        )
    if error.startswith(("Table parser exceeded", "Table is unreadable")):
        return BlockInfo(
            kind="table_format",
            evidence=error,
            suggestion="Check the file format or use a smaller export.",
        )
    return None
