from pathlib import Path

import pytest

from hearth.engine.direct.resources import from_raw
from hearth.reading.focus import Export
from tests.support.documents import FIXTURES, raw, read

_BOOK = (FIXTURES / "stock.xls").read_bytes()


@pytest.mark.parametrize(
    "content_type",
    [
        "application/octet-stream",
        "application/vnd.ms-excel",
        "text/csv",
        # Some servers call an old Excel file by the new format's type.
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ],
)
def test_old_excel_files_read_as_sheet_tables(content_type: str) -> None:
    doc = from_raw(raw(_BOOK, content_type))
    assert doc is not None and doc.status == "ok" and doc.content_type == "office"
    assert "## Sheet: Stock (3 rows x 4 columns)" in doc.markdown
    assert "| Apple | 3 | 1.5 | 2026-03-04 |\n| Pear | 7 | 2 | 2026-03-05 |" in doc.markdown
    assert "Plum arrives later" in doc.markdown and "The sheet is empty." in doc.markdown


def test_a_sheet_that_starts_below_the_first_cell_keeps_its_row_numbers() -> None:
    doc = from_raw(raw((FIXTURES / "offset.xls").read_bytes()))
    assert doc is not None
    assert "## Sheet: One (5 rows x 4 columns)" in doc.markdown
    assert "|  |  | Fruit | Count |" in doc.markdown


def test_a_damaged_old_excel_file_is_saved_and_reported() -> None:
    doc = from_raw(raw(_BOOK[:700]))
    assert doc is not None and doc.status == "unsupported" and doc.saved_path


@pytest.mark.parametrize("name", ["stock.xls", "download"])
async def test_a_query_selects_rows_of_an_old_excel_file(name: str) -> None:
    doc = await read(_BOOK, f"https://raw.githubusercontent.com/a/b/{name}", query="Pear Count")
    assert doc.ok and doc.meta["table_lookup"] == "true"
    assert "Pear" in doc.markdown and "| Apple" not in doc.markdown


async def test_a_save_writes_every_row_of_an_old_excel_file(tmp_path: Path) -> None:
    target = tmp_path / "out.csv"
    doc = await read(
        _BOOK, "https://raw.githubusercontent.com/a/b/stock.xls", export=Export("", str(target))
    )
    assert doc.ok and doc.meta.get("table_export"), doc.block
    written = Path(doc.meta["table_export"]).read_text(encoding="utf-8")  # noqa: ASYNC240 - a test
    assert "Apple" in written and "Plum arrives later" in written
