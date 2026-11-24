"""Recover row boundaries, table headings and original context from Markdown."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from hearth.passage_blocks import Block, Heading
from hearth.passage_forms import filing_header, form_headings, is_fee_row, is_pdf_page

_PIPE = re.compile(r"(?<!\\)\|")
LINK_TARGET = re.compile(r"\]\(https?://[^\s)]+\)")
IMAGE = re.compile(r"\[\[Image: [^\]]*\]\](?:\([^)]*\))?")
NUMBER_CELL = re.compile(r"^(?:[$+\u2212-]|\\-)?\s*[\d.,]+(?:\s*[%$])?$")
_GFM_SEPARATOR = re.compile(r":?-+:?")
SUBHEADING = re.compile(r"^#{1,6}\s+")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_BOLD_CELL = re.compile(r"\*\*[^*]+\*\*")
_MAX_HEADER_LINES = 4


def cells(row: str) -> tuple[str, ...]:
    text = row.strip().removeprefix("|").removesuffix("|")
    return tuple(c.strip() for c in _PIPE.split(text))


def _line(row: Sequence[str]) -> str:
    return "| " + " | ".join(row) + " |"


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    lines: tuple[str, ...]
    group: str = ""


@dataclass(frozen=True, slots=True)
class Table:
    block: Block
    caption: str
    headers: tuple[str, ...]
    rows: tuple[Row, ...]
    label_column: int
    note: str
    column_note: str
    pdf_page: str
    date_owner: Heading | None = None

    def render(self, rows: Sequence[Row], column: int | None, *, compact: bool = False) -> Block:
        body = []
        group = ""
        for row in rows:
            if row.group and row.group != group:
                body.append(row.group)
                group = row.group
            body.extend(row.lines)
        lines = (*self.headers, *body)
        if column is not None:
            lines = tuple(
                IMAGE.sub("", _project(line, self.label_column, column)) for line in lines
            )
        if compact:
            lines = tuple(LINK_TARGET.sub("]", line) for line in lines)
        note = self.note if any(r"\-" in line for row in rows for line in row.lines) else ""
        if column is not None:
            note = self.column_note or note
        text = "\n\n".join(filter(None, (self.pdf_page, self.caption, "\n".join(lines), note)))
        block = (
            form_headings(self.block, [row.label for row in rows]) if self.pdf_page else self.block
        )
        return replace(
            block,
            text=text,
            source=text,
            words=len(text.split()),
            omitted_records=len(self.rows) - len(rows),
        )


def _project(line: str, label: int, column: int) -> str:
    row = cells(line)
    return _line([row[i] if i < len(row) else "" for i in sorted({label, column})])


def _header_end(rows: Sequence[tuple[str, ...]]) -> int:
    top = rows[0]
    count = 2
    for cells in rows[2 : 2 + _MAX_HEADER_LINES]:
        if len(cells) != len(top) or not any(cells):
            break
        if uniform_cells(top) and not cells[0] and cells[1]:
            break
        # Government spreadsheets and financial statements commonly place dates
        # under a group of column names after the GFM separator.
        if cells[0] and not (
            cells[0] == top[0]
            or (
                count == 2
                and all(_BOLD_CELL.fullmatch(c) for c in cells if c)
                and not any(NUMBER_CELL.fullmatch(c.strip("*")) for c in cells)
            )
            or (sum(map(bool, top)) == 1 and not any(NUMBER_CELL.match(cell) for cell in cells[1:]))
        ):
            break
        count += 1
        top = cells
    return count


def _data_rows(
    lines: Sequence[str], cells: Sequence[tuple[str, ...]], label: int
) -> tuple[Row, ...]:
    rows: list[Row] = []
    # Indented row labels otherwise look like unlimited continuations of the first key.
    indented = label == 0 and all(
        not parts[0] or uniform_cells(parts) for parts in cells if any(parts)
    )
    # Repeated label-only rows in a numeric table scope the values beneath them.
    grouped = bool(cells and len(cells[0]) >= 3 and sum(_group_label(c) for c in cells) >= 2)
    group = ""
    after_group = False
    for line, parts in zip(lines, cells, strict=True):
        heading = SUBHEADING.match(parts[0])
        # A field heading across the table is mirrored in every column or written once.
        once = bool(heading) and len(parts) > 1 and not any(parts[1:])
        if once or (uniform_cells(parts) and (indented or heading)):
            group = line
            if match := heading:
                rows.append(Row(parts[0][match.end() :], (), group))
            continue
        if grouped and _group_label(parts):
            group = group + "\n" + line if after_group else line
            after_group = True
            continue
        after_group = False
        if indented:
            key = next((cell for cell in parts if cell), "")
        else:
            key = parts[label] if label < len(parts) else ""
        # Some comparison tables alternate a mirrored field heading and a value row.
        if rows and not rows[-1].lines:
            rows[-1] = replace(rows[-1], lines=(line,))
            continue
        # An index can repeat the name of the requested table. Its cells point
        # elsewhere in the same document and do not contain that table's values.
        if (
            rows
            and rows[-1].group == group
            and (key == rows[-1].label or not key)
            and any(parts)
            and len(rows[-1].lines) < 4
        ):
            last = rows[-1]
            rows[-1] = replace(last, lines=(*last.lines, line))
        elif key and not all(
            not cell or (cell.startswith("[") and "#" in cell.partition("](")[2]) for cell in parts
        ):
            rows.append(Row(key, (line,), group))
    return tuple(row for row in rows if row.lines)


def uniform_cells(cells: tuple[str, ...]) -> bool:
    return len(cells) > 1 and bool(cells[0]) and all(c == cells[0] for c in cells)


def _group_label(cells: tuple[str, ...]) -> bool:
    return bool(cells[0] and cells[0][0].isalpha() and not any(cells[1:]))


def _caption(page: Sequence[Block], i: int) -> str:
    lines = []
    block = page[i]
    for previous in reversed(page[max(0, i - 2) : i]):
        text = previous.text
        if (
            previous.path != block.path
            or previous.kind != "prose"
            or not text
            or len(text) > 130
            or "\n" in text
            or text.startswith(("<!--", "[", "-", "!", "$"))
            or text.endswith((".", "?", "!"))
        ):
            break
        lines.append(text)
    return "\n\n".join(reversed(lines))


def _missing_note(block: Block) -> str:
    if block.kind != "code" or not block.text.startswith("```\n"):
        return ""
    # The BLS release explains its dash values immediately above the table.
    for paragraph in reversed(block.text.split("\n\n")):
        flat = " ".join(paragraph.split())
        if "did not collect" in flat and "data" in flat:
            return flat.split(" ----", 1)[0][:700].rstrip()
    return ""


def parse_tables(page: Sequence[Block]) -> Iterator[Table]:
    pdf_labels: tuple[str, ...] = ()
    pdf_page = ""
    prior_headings: dict[tuple[Heading, ...], Heading] = {}
    for i, block in enumerate(page):
        if block.path and not _YEAR.fullmatch(block.path[-1].title):
            prior_headings[block.path[:-1]] = block.path[-1]
        if is_pdf_page(block.text):
            pdf_page, pdf_labels = block.text, ()
        elif pdf_page and (labels := filing_header(block.text)):
            pdf_labels = labels
        if block.kind != "table":
            continue
        lines = block.text.splitlines()
        if len(lines) < 3:
            continue
        parsed = tuple(map(cells, lines))
        if not all(_GFM_SEPARATOR.fullmatch(c) for c in parsed[1]):
            continue
        end = _header_end(parsed)
        headers = tuple(lines[:end])
        body, values = lines[end:], parsed[end:]
        if len(parsed[0]) == len(pdf_labels) and is_fee_row(parsed[0][0], parsed[0][-1]):
            # A ruled PDF fragment can start with a data row. Keep that row and
            # the explicit column labels extracted earlier on the same page.
            headers = (_line(pdf_labels), lines[1])
            body, values = [lines[0], *lines[2:]], (parsed[0], *parsed[2:])
        # Timetables may put a numeric fare zone before the station's actual label.
        label = next((j for j, name in enumerate(parsed[0][:2]) if " name" in name.lower()), 0)
        rows = _data_rows(body, values, label)
        if rows:
            prior = page[i - 1] if i else None
            # An age column can depend on the schedule's notes even when it
            # names a dose directly (e.g. the CDC schedule's prefatory warning).
            column_note = (
                prior.text
                if prior
                and prior.path == block.path
                and len(prior.text) < 500
                and "must be read with" in prior.text.lower()
                else ""
            )
            yield Table(
                block,
                _caption(page, i),
                headers,
                rows,
                label,
                _missing_note(prior) if prior else "",
                column_note,
                pdf_page,
                prior_headings.get(block.path[:-1])
                if block.path and _YEAR.fullmatch(block.path[-1].title)
                else None,
            )
