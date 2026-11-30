"""The reply's account of a save of a data file's rows (table_export.py writes them)."""

from typing import Any

from hearth.engine.table_archive import size_text


def saved_summary(counts: dict[str, Any]) -> str:
    """Rows and sheets written, the size and format, and why the save stopped short."""
    rows, sheets = int(counts.get("rows", 0)), int(counts.get("sheets", 0))
    kind = "CSV" if counts.get("format") == "csv" else "Markdown tables"
    text = (
        f"{rows:,} rows of {sheets} sheet{'s' if sheets != 1 else ''}, "
        f"{size_text(int(counts.get('bytes', 0)))}, {kind}"
    )
    if (matched := counts.get("matched")) is not None:
        text += f"; the query matched {int(matched):,} rows"
    if stopped := counts.get("stopped"):
        text += f"; PARTIAL: the save stopped at {stopped}"
    return text
