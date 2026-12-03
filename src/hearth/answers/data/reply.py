"""Choose the reply for a typed document: records, fields by path, a selection or a shape."""

import shlex
from dataclasses import dataclass, field
from datetime import datetime

from hearth.answers.data import sdmx_json
from hearth.answers.data.json_cells import dotted
from hearth.answers.data.json_object import names_a_field as object_names_a_field
from hearth.answers.data.json_object import object_view
from hearth.answers.data.json_records import NoRecords, Records, facts, find_records, weight
from hearth.answers.data.json_rows import names_a_field, rows_view
from hearth.answers.data.json_terms import Ask
from hearth.answers.data.output import Question, matching_reply
from hearth.answers.data.shape import MAX_ROWS, PREVIEW_CHARS, at_path, preview
from hearth.answers.data.xml_lists import harmonized
from hearth.reading.continuation import next_read
from hearth.structured.tree import Data, exact_path, parse, requested_path
from hearth.tools.caller import arg, command, data_body, scrape_step, sizing, words

# Short JSON responses often contain only a handful of complete records.
_SMALL_JSON_CHARS = 8 * 1024
EMPTY = "The source answered with an empty list: no record matched this request."


def _raw_step() -> str:
    if sizing():
        return "Use save_to (CLI: -o) for all data, or omit query and set offset=0 to page."
    if command() != "scrape":
        return "Get all data with " + scrape_step('save_to="p.md"', "-o FILE") + "."
    return (
        f"Use {arg('save_to')} for all data, or omit {arg('query')} "
        f"and set {arg('offset', 0)} to page."
    )


@dataclass(frozen=True, slots=True)
class DataReply:
    label: str
    body: str
    footer: str = field(default_factory=_raw_step)


def render_data(
    text: str,
    kind: str,
    query: str | None,
    limit: int,
    fetched_at: datetime,
    offset: int | None = None,
) -> DataReply | None:
    """None keeps the text rendering: small or malformed data, or raw paging by offset."""
    if kind == "xml" and (rows := _xml_rows(text, query, limit, fetched_at, offset)):
        return rows
    if kind != "json":
        return _typed(text, kind, query, limit, fetched_at) if offset is None else None
    if (parsed := parse(text, kind)) is None:
        return None
    (value,) = parsed
    try:
        return _json(value, text, query, limit, fetched_at, offset)
    except (ValueError, RecursionError):
        return None


def _xml_rows(
    text: str, query: str | None, limit: int, at: datetime, offset: int | None
) -> DataReply | None:
    """An XML list of repeated elements (feed entries, sitemap urls) reads as rows.

    arXiv's Atom answer showed one sample entry of 12 (2026-11-26 research re-run). Any
    other XML keeps its shape or selection reply.
    """
    if (parsed := parse(text, "xml")) is None:
        return None
    try:
        value = harmonized(parsed[0])
        found = find_records(value)
        if not isinstance(found, Records):
            return None
        if query:
            return _field_view(value, found, query, limit, at, objects=False)
        return _rows(found, value, limit, offset or 0, None, data_body(xml=True))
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


def _json(  # noqa: PLR0911 - ordered projections of JSON data
    value: Data, text: str, query: str | None, limit: int, at: datetime, offset: int | None
) -> DataReply | None:
    if query and (path := requested_path(value, query)):
        room = min(limit, PREVIEW_CHARS) if path == (query.strip(),) else limit
        return DataReply(*at_path(value, path, room))
    if (table := sdmx_json.read(value)) is not None:
        # An SDMX-JSON data message reads as labelled rows, one per observation.
        return DataReply(*sdmx_json.render(table, query, limit, offset or 0))
    found = find_records(value)
    if isinstance(found, NoRecords):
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
    view = _field_view(value, found, query, limit, at, objects=True)
    return view or DataReply(*matching_reply(value, query, limit, at))


def _field_view(
    value: Data,
    found: Records | NoRecords | None,
    query: str,
    limit: int,
    at: datetime,
    *,
    objects: bool,
) -> DataReply | None:
    """The rows or fields view led by the fields a question names; None when it picks records."""
    if exact_path(query) or (isinstance(value, dict) and query.strip() in value):
        return None
    q = Question.parse(query, at, value)
    if q.identifiers or q.literals or q.patterns or q.date.active or not q.words:
        return None
    ask = Ask.of(q.words, q.names, query)
    if isinstance(found, Records) and names_a_field(found, ask):
        body = data_body(xml=not objects)
        single = _single(found, value, limit, ask) if objects else None
        return single or _rows(found, value, limit, 0, ask, body)
    if objects and found is None and isinstance(value, dict):
        view = object_view(value, limit, ask) if object_names_a_field(value, ask) else None
        if view is not None:
            return DataReply("Fields by path, the asked ones first:", view.body, data_body())
    return None


def _rows(
    found: Records, value: Data, limit: int, start: int, ask: Ask | None, body: str | None = None
) -> DataReply:
    body = body or data_body()
    where = dotted(found.path)
    if start and start >= len(found.items):
        past = (
            f"{arg('offset', start)} is past the last record: {where} holds {len(found.items):,}."
        )
        return DataReply("Records:", past, body)
    reply = rows_view(found, value, limit, start, ask)
    if ask:
        step = (
            f"Omit {arg('query')} to list the records in order; " if command() == "scrape" else ""
        )
    elif reply.next_offset is not None:
        mcp_args = f"offset={reply.next_offset}"
        cli_args = f"--offset {reply.next_offset}"
        if reply.retry_chars is not None:
            mcp_args += f", max_chars={reply.retry_chars}"
            cli_args += f" --max-chars {reply.retry_chars}"
            body = f"Record {start} needs a larger {arg('max_chars')}. " + body
        if concrete := next_read(offset=reply.next_offset, max_chars=reply.retry_chars):
            body += "\nNext records: " + concrete
            step = ""
        else:
            next_rows = (words if command() == "scrape" else scrape_step)(mcp_args, cli_args)
            step = f"Next records: {next_rows}; "
    else:
        step = ""
    label = "Records, one line each, the asked fields first:" if ask else "Records, one line each:"
    return DataReply(label, reply.body, step + body)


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
    query = (
        words(
            f"Query a path such as {example} for one value whole; ",
            f"Use --query {shlex.quote(example)} for one value whole; ",
        )
        if example
        else ""
    )
    if command() != "scrape":
        return data_body()
    return query + (f"{arg('offset', 0)} pages the raw body; " if raw else "") + data_body()
