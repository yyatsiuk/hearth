"""Choose the reply for a typed document: records, fields by path, a selection or a shape."""

from dataclasses import dataclass
from datetime import datetime

from hearth.data_output import Question, matching_reply
from hearth.data_shape import MAX_ROWS, PREVIEW_CHARS, preview
from hearth.data_tree import Data, exact_path, parse
from hearth.json_cells import dotted
from hearth.json_object import names_a_field as object_names_a_field
from hearth.json_object import object_view
from hearth.json_records import NoRecords, Records, facts, find_records, weight
from hearth.json_rows import names_a_field, rows_view
from hearth.json_terms import Ask

_RAW = "Use save_to (CLI: -o) for all data, or omit query and set offset=0 to page."
_BODY = "save_to (CLI: -o) with a path ending in .json writes the exact JSON body."
# Short JSON responses often contain only a handful of complete records.
_SMALL_JSON_CHARS = 8 * 1024
EMPTY = "The source answered with an empty list: no record matched this request."


@dataclass(frozen=True, slots=True)
class DataReply:
    label: str
    body: str
    footer: str = _RAW


def render_data(
    text: str,
    kind: str,
    query: str | None,
    limit: int,
    fetched_at: datetime,
    offset: int | None = None,
) -> DataReply | None:
    """None keeps the text rendering: small or malformed data, or raw paging by offset."""
    if kind != "json":
        return _typed(text, kind, query, limit, fetched_at) if offset is None else None
    if (parsed := parse(text, kind)) is None:
        return None
    (value,) = parsed
    try:
        return _json(value, text, query, limit, fetched_at, offset)
    except (ValueError, RecursionError):
        return None


def _typed(text: str, kind: str, query: str | None, limit: int, at: datetime) -> DataReply | None:
    if query is None and len(text) <= min(limit, PREVIEW_CHARS):
        return None
    if (parsed := parse(text, kind)) is None:
        return None
    (value,) = parsed
    try:
        if query:
            return DataReply(*matching_reply(value, query, limit, at))
        return DataReply("Data shape:", preview(value, limit))
    except (ValueError, RecursionError):
        return None


def _json(
    value: Data, text: str, query: str | None, limit: int, at: datetime, offset: int | None
) -> DataReply | None:
    found = find_records(value)
    if isinstance(found, NoRecords) and not (query and exact_path(query)):
        return _empty(value, found)
    if query:
        return _asked(value, found, query, limit, at)
    if isinstance(found, Records):
        single = _single(found, value, limit, None) if not offset else None
        return single or _rows(found, value, limit, offset or 0, None)
    if offset is not None or len(text) <= min(limit, PREVIEW_CHARS):
        return None
    return _whole(value, text, limit)


def _whole(value: Data, text: str, limit: int) -> DataReply | None:
    """A document without records: its fields by path, or the shape when too irregular."""
    if isinstance(value, dict) and (view := object_view(value, limit, None)):
        return DataReply("Fields by path:", view.body, _object_footer(view.example))
    small = len(text) <= _SMALL_JSON_CHARS and _few(value)
    if small and len(text) <= limit:
        return None
    return DataReply("Data shape:", preview(value, limit, show_values=small))


def _few(value: Data) -> bool:
    collections = value.values() if isinstance(value, dict) else (value,)
    return all(not isinstance(items, list) or len(items) <= MAX_ROWS for items in collections)


def _asked(
    value: Data, found: Records | NoRecords | None, query: str, limit: int, at: datetime
) -> DataReply:
    """A question that only names fields orders the view; one that picks records selects.

    An identifier, a quoted value, a glob or a date window keeps the selection reply
    (docs/DESIGN.md section 8, Structured reads).
    """
    if not exact_path(query) and not (isinstance(value, dict) and query.strip() in value):
        q = Question.parse(query, at, value)
        picks = q.identifiers or q.literals or q.patterns or q.date.active
        ask = Ask.of(q.words, q.names, query)
        if not picks and q.words and isinstance(found, Records) and names_a_field(found, ask):
            return _single(found, value, limit, ask) or _rows(found, value, limit, 0, ask)
        if not picks and q.words and found is None and isinstance(value, dict):
            view = object_view(value, limit, ask) if object_names_a_field(value, ask) else None
            if view is not None:
                return DataReply("Fields by path, the asked ones first:", view.body, _BODY)
    return DataReply(*matching_reply(value, query, limit, at))


def _rows(found: Records, value: Data, limit: int, start: int, ask: Ask | None) -> DataReply:
    where = dotted(found.path)
    if start and start >= len(found.items):
        body = f"offset={start} is past the last record: {where} holds {len(found.items):,}."
        return DataReply("Records:", body, _BODY)
    reply = rows_view(found, value, limit, start, ask)
    if ask:
        step = "Omit query to list the records in order; "
    elif reply.next_offset is not None:
        step = f"Next records: offset={reply.next_offset}; "
    else:
        step = ""
    label = "Records, one line each, the asked fields first:" if ask else "Records, one line each:"
    return DataReply(label, reply.body, step + _BODY)


def _single(found: Records, value: Data, limit: int, ask: Ask | None) -> DataReply | None:
    """A lone large record reads better as its fields by path than as one capped line."""
    item = found.items[0]
    if len(found.items) != 1 or not isinstance(item, dict) or weight(item) <= PREVIEW_CHARS:
        return None
    source, paging, _ = facts(value, found.path)
    view = object_view(item, limit - len(source) - len(paging) - 2, ask, (*found.path, 0))
    if view is None:
        return None
    body = "\n".join(filter(None, (" ".join(filter(None, (source, paging))), view.body)))
    label = "The only record, fields by path" + (", the asked ones first:" if ask else ":")
    # In a record list, offset counts records, so the footer offers no raw paging here.
    return DataReply(label, body, _object_footer(view.example, raw=False))


def _empty(value: Data, found: NoRecords) -> DataReply:
    source, paging, _ = facts(value, found.path)
    where = f" ({dotted(found.path)})" if found.path else ""
    body = EMPTY.replace("empty list:", f"empty list{where}:")
    footer = "Check the request's filters (spelling, letter case, dates) before concluding "
    footer += "that no such record exists."
    return DataReply("No records.", " ".join(filter(None, (body, source, paging))), footer)


def _object_footer(example: str, *, raw: bool = True) -> str:
    query = f"Query a path such as {example} for one value whole; " if example else ""
    return query + ("offset=0 pages the raw body; " if raw else "") + _BODY
