"""Recover row boundaries, table headings and original context from Markdown."""

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, Heading
from hearth.answers.passages.forms import filing_header, form_headings, is_fee_row, is_pdf_page
from hearth.answers.passages.label_rows import label_scopes
from hearth.answers.passages.table_headers import table_caption, table_header_end, uniform_cells
from hearth.engine.content import word_count
from hearth.reply_memo import per_reply_by_identity
from hearth.text.markdown_cells import cells

LINK_TARGET = re.compile(r"\]\(https?://[^\s)]+\)")
IMAGE = re.compile(r"\[\[Image: [^\]]*\]\](?:\([^)]*\))?")
_GFM_SEPARATOR = re.compile(r":?-+:?")
SUBHEADING = re.compile(r"^#{1,6}\s+")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_RUN = 4  # lines one row holds; a longer run continues in further rows


def _line(row: Sequence[str]) -> str:
    return "| " + " | ".join(row) + " |"


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    lines: tuple[str, ...]
    group: str = ""
    leads: bool = False  # A label row: the rows whose group is its line are what it labels.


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
    caption_start: Block | None = None

    def render(self, rows: Sequence[Row], column: int | None, *, compact: bool = False) -> Block:
        body = []
        group = ""
        rows = self._with_labelled(rows)
        for row in rows:
            if row.group and row.group != group:
                body.append(row.group)
                group = row.group
            body.extend(row.lines)
            if row.leads:
                group = row.lines[0]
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
            read_anchor=rows[0].lines[0] if rows and rows[0].lines else "",
            start=self.caption_start.start if self.caption_start else block.start,
            word_start=self.caption_start.word_start if self.caption_start else block.word_start,
            words=word_count(text),
            # Omitted rows are counted separately from words between source tables.
            source_end_word=block.word_start + block.words,
            omitted_records=len(self.rows) - len(rows),
        )

    def _with_labelled(self, rows: Sequence[Row]) -> tuple[Row, ...]:
        """A label row shown brings every row it labels, in table order."""
        heads = {row.lines[0] for row in rows if row.leads and row.lines}
        if not heads:
            return tuple(rows)
        chosen = set(rows)
        return tuple(r for r in self.rows if r in chosen or r.group in heads)


def _project(line: str, label: int, column: int) -> str:
    row = cells(line)
    return _line([row[i] if i < len(row) else "" for i in sorted({label, column})])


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
    scopes = {} if grouped else label_scopes(cells)
    scope_of = {j: lines[i] for i, kids in scopes.items() for j in kids}
    for n, (line, parts) in enumerate(zip(lines, cells, strict=True)):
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
        here = scope_of.get(n, group)  # a row under a label row carries that label row's line
        continues = bool(
            rows
            and rows[-1].group == here
            and not rows[-1].leads
            and (key == rows[-1].label or not key)
            and any(parts)
        )
        if continues and len(rows[-1].lines) < _RUN:
            last = rows[-1]
            rows[-1] = replace(last, lines=(*last.lines, line))
        elif key and not all(
            not cell or (cell.startswith("[") and "#" in cell.partition("](")[2]) for cell in parts
        ):
            rows.append(Row(key, (line,), here, leads=n in scopes))
        elif continues:
            # A run of unlabelled lines longer than a row holds goes on as further rows under
            # the same label, as a repeated label does. They were dropped without a mark.
            rows.append(Row(rows[-1].label, (line,), here))
        elif not rows and not key and any(parts) and len(parts) == 2:
            # A two-column question table can start with its first question as the header
            # row and that answer as a body row with an empty first cell (dir.ca.gov's
            # minimum wage FAQ, 2026-11-26). The answer is a row; it was dropped.
            rows.append(Row("", (line,), group))
    return tuple(row for row in rows if row.lines)


def _group_label(cells: tuple[str, ...]) -> bool:
    return bool(cells[0] and cells[0][0].isalpha() and not any(cells[1:]))


def _missing_note(block: Block) -> str:
    if block.kind != "code" or not block.text.startswith("```\n"):
        return ""
    # The BLS release explains its dash values immediately above the table.
    paragraphs = block.text.removeprefix("```\n").removesuffix("\n```").split("\n\n")
    for paragraph in reversed(paragraphs):
        flat = " ".join(paragraph.split())
        if "did not collect" in flat and "data" in flat:
            note = flat.split(" ----", 1)[0][:700].rstrip()
            # The release lead states which measurement is available alongside the missing one.
            lead = next(
                (
                    " ".join(p.split())
                    for p in paragraphs
                    if re.search(r"\d(?:\.\d+)? (?:percent|per cent)\b", p)
                ),
                "",
            )
            return lead + "\n\n" + note if lead and len(lead) < 500 and lead not in note else note
    return ""


@per_reply_by_identity
def all_tables(page: tuple[Block, ...]) -> tuple[Table, ...]:
    return tuple(parse_tables(page))


def parse_tables(
    page: Sequence[Block], *, include: Callable[[Block], bool] | None = None
) -> Iterator[Table]:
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
        if block.kind != "table" or (include is not None and not include(block)):
            continue
        lines = block.text.splitlines()
        if len(lines) < 3:
            continue
        parsed = tuple(map(cells, lines))
        if not all(_GFM_SEPARATOR.fullmatch(c) for c in parsed[1]):
            continue
        end = table_header_end(parsed)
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
            caption = table_caption(page, i)
            note_index = page.index(caption[0], max(0, i - 6), i) - 1 if caption else i - 1
            yield Table(
                block,
                "\n\n".join(part.text for part in caption),
                headers,
                rows,
                label,
                _missing_note(page[note_index]) if note_index >= 0 else "",
                column_note,
                pdf_page,
                prior_headings.get(block.path[:-1])
                if block.path and _YEAR.fullmatch(block.path[-1].title)
                else None,
                caption[0] if caption else None,
            )
