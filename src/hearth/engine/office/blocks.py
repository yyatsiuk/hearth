"""Paragraphs and table rows from an old office file, collected into Markdown."""

from __future__ import annotations

from hearth.text.markdown_table import table

# A file can repeat a short table row for megabytes; wider rows than this are layout noise.
_MAX_CELLS = 64


class Blocks:
    """A builder: the readers add text in document order and take the Markdown at the end."""

    def __init__(self) -> None:
        self._done: list[str] = []
        self._rows: list[list[object]] = []
        self._cells: list[str] = []
        self._in_cell: list[str] = []

    def paragraph(self, text: str, level: int = 0) -> None:
        text = _tidy(text)
        if not text:
            return
        self._end_table()
        if level:
            text = "#" * min(level, 6) + " " + " ".join(text.split())
        self._done.append(text)

    def cell_text(self, text: str) -> None:
        """A paragraph inside a table cell that goes on."""
        if words := " ".join(text.split()):
            self._in_cell.append(words)

    def end_cell(self, text: str) -> None:
        self.cell_text(text)
        if len(self._cells) < _MAX_CELLS:
            self._cells.append(" ".join(self._in_cell))
        self._in_cell = []

    def end_row(self) -> None:
        if any(self._cells):
            self._rows.append(list(self._cells))
        self._cells = []

    def _end_table(self) -> None:
        if self._in_cell:
            self.end_cell("")
        self.end_row()
        if self._rows:
            width = max(len(row) for row in self._rows)
            self._done.append(table([row + [""] * (width - len(row)) for row in self._rows]))
            self._rows = []

    def markdown(self) -> str:
        self._end_table()
        return "\n\n".join(self._done)


def _tidy(text: str) -> str:
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)
