"""Markdown for an aligned PDF grid or its unassigned rows of text."""

from dataclasses import dataclass

from hearth.engine.pdf_frame import Bbox

ALIGNMENT_NOTE = "Columns could not be aligned."


@dataclass(frozen=True, slots=True)
class PdfTable:
    bbox: Bbox
    rows: tuple[tuple[str, ...], ...]

    unaligned_header_rows: int | None = None

    @property
    def top(self) -> float:
        return self.bbox[1]

    def markdown(self) -> str:
        def row(cells: tuple[str, ...]) -> str:
            return "| " + " | ".join(cell.replace("|", r"\|") for cell in cells) + " |"

        if self.unaligned_header_rows is not None:
            lines = [" ".join(filter(None, cells)) for cells in self.rows]
            lines.insert(self.unaligned_header_rows, ALIGNMENT_NOTE)
            return "  \n".join(lines)

        header, *body = self.rows
        divider = "| " + " | ".join("---" for _ in header) + " |"
        return "\n".join([row(header), divider, *(row(cells) for cells in body)])
