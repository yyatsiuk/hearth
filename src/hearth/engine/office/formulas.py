"""Formula cells whose result a workbook never stored, shown by their formula and never calculated.

Excel stores a formula and its last result side by side. openpyxl, Apache POI and other writers
store the formula and an empty result, so a reader that takes saved results only sees a blank:
the cell vanished, and a row of such cells (a totals row) vanished with it. hearth does not
evaluate formulas; it keeps the cell, says what it is and counts it in the reply.

The mark does not start with `=`, `+`, `-` or `@`, so a spreadsheet that opens a saved CSV reads
it as text, and it is not a number, so no one takes it for a value.
"""

import re
from collections.abc import Iterable

from lxml import etree

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_FORMULA_CELLS = etree.XPath("./s:c[s:f]", namespaces={"s": _NS})
_REFERENCE = re.compile(r"([A-Z]+)")
_F = f"{{{_NS}}}f"
_V = f"{{{_NS}}}v"
# The words every reply uses, so a count of them in a reply or a saved file is exact.
UNSAVED = "[no saved result: "
_LIMIT = 80


def marker(formula: str) -> str:
    """The cell's text: its formula, cut at a readable length, or the word when it has none."""
    text = " ".join(formula.split())
    if len(text) > _LIMIT:
        text = text[: _LIMIT - 1] + "…"
    return f"{UNSAVED}{text or 'formula'}]"


def marks_in(rows: Iterable[Iterable[object]]) -> int:
    """How many cells of the rows are marks of an unsaved formula result."""
    return sum(isinstance(v, str) and v.startswith(UNSAVED) for row in rows for v in row)


def shown_note(count: int) -> str:
    """The sentence beside rows that show `count` marks; empty when none."""
    if not count:
        return ""
    cells = "1 formula cell shown has" if count == 1 else f"{count} formula cells shown have"
    return (
        f"{cells} no saved result ({UNSAVED}formula]): the file stores the formula only, and "
        "hearth does not calculate formulas."
    )


def saved_note(count: int) -> str:
    """The clause a save's summary adds for the marks it wrote; empty when none."""
    if not count:
        return ""
    cells = "1 formula cell has" if count == 1 else f"{count} formula cells have"
    return f"{cells} no saved result, written as {UNSAVED}formula]"


def _saved(cell: etree._Element) -> bool:
    """Whether the cell holds a stored result: a value, or a stored empty text."""
    value = cell.find(_V)
    if value is not None and value.text:
        return True
    # A formula that evaluated to the empty string is stored as t="str" with an empty value.
    return cell.get("t") in {"str", "inlineStr"}


class Formulas:
    """One sheet's formula cells, read row by row in order.

    A shared formula is written once, with its text, and followed by cells that carry only its
    index; those are translated from the first cell's position, as spreadsheets do.
    """

    def __init__(self) -> None:
        self._shared: dict[str, tuple[str, str]] = {}

    def _text(self, cell: etree._Element, formula: etree._Element, coordinate: str) -> str:
        text = formula.text or ""
        kind = formula.get("t")
        if kind == "shared":
            index = formula.get("si", "")
            if text:
                self._shared[index] = ("=" + text, coordinate)
                return "=" + text
            if index in self._shared:
                # openpyxl loads slowly and only workbooks reach this line.
                from openpyxl.formula.translate import Translator, TranslatorError  # noqa: PLC0415

                source, origin = self._shared[index]
                try:
                    return str(Translator(source, origin=origin).translate_formula(coordinate))
                except TranslatorError:
                    return ""  # an unreadable formula is still reported, without its text
            return ""  # its first cell lay in a row that was not read
        if kind == "dataTable":
            return ""
        return "=" + text if text else ""

    def unsaved(self, row: etree._Element) -> dict[int, str]:
        """Columns (1 is A) of the row's formula cells with no stored result, with their marks.

        Reading every row keeps the shared formulas known; a row with no formula costs one
        path lookup.
        """
        cells = _FORMULA_CELLS(row)
        if not cells:
            return {}
        found: dict[int, str] = {}
        for cell in cells:
            formula = cell.find(_F)
            assert formula is not None
            reference = cell.get("r")
            if reference:
                column = _column(reference)
            else:
                # Cells without a reference follow one another from the row's first column.
                column = row.index(cell) + 1
                reference = f"{_letters(column)}{row.get('r') or 1}"
            text = self._text(cell, formula, reference)
            if not _saved(cell):
                found[column] = marker(text)
        return found


def _column(reference: str) -> int:
    """The column of a cell reference such as "AB12": A is 1, AB is 28."""
    match = _REFERENCE.match(reference.upper())
    column = 0
    for letter in match[1] if match else "A":
        column = column * 26 + ord(letter) - 64
    return column


def _letters(column: int) -> str:
    name = ""
    while column:
        column, rest = divmod(column - 1, 26)
        name = chr(65 + rest) + name
    return name
