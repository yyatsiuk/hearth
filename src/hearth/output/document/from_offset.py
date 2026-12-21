"""A document read from an offset: the text after it, with the table header it falls under."""

from hearth.models import Document

_RULE = "|"


def _table_header(text: str, line_start: int) -> str:
    """The first two lines of the table whose row starts at `line_start`, or an empty string."""
    lines = text[:line_start].splitlines(keepends=True)
    first = len(lines)
    while first and lines[first - 1].startswith(_RULE):
        first -= 1
    run = [*lines[first:], *text[line_start:].splitlines(keepends=True)[:2]]
    table = []
    for line in run:
        if not line.startswith(_RULE):
            break
        table.append(line)
    if len(table) < 3 or not set(table[1].strip().strip("|").replace("|", "")) <= set(":- "):
        return ""
    return "".join(table[:2])


def from_offset(doc: Document, offset: int) -> Document:
    """The document's text after `offset`; `from_offset` in its meta maps positions back.

    An offset inside a table starts at that row and repeats the table's header above it, so the
    columns of a row read on stay labelled. Printed offsets add the position back (`base_offset`).
    """
    text = doc.markdown
    offset = min(offset, len(text))
    line_start = text.rfind("\n", 0, offset) + 1
    header = _table_header(text, line_start) if text.startswith(_RULE, line_start) else ""
    start = line_start if header else offset
    tail = header + text[start:]
    meta = {**doc.meta, "from_offset": str(base_offset(doc) + start - len(header))}
    return doc.model_copy(update={"markdown": tail, "meta": meta})


def base_offset(doc: Document) -> int:
    """Where this document's text began in the page it was cut from; 0 for a whole page."""
    value = doc.meta.get("from_offset", "0")
    return int(value) if value.lstrip("-").isdecimal() else 0
