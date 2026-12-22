"""Choose the reply for a typed document: records, fields by path, a selection or a shape."""

import shlex
from dataclasses import dataclass, field, replace
from datetime import datetime

from hearth.answers.data import sdmx_json
from hearth.answers.data.json_cells import dotted
from hearth.answers.data.json_facts import Facts, OtherList, facts, lists_note
from hearth.answers.data.json_lookup import picks_by_name
from hearth.answers.data.json_object import names_a_field as object_names_a_field
from hearth.answers.data.json_object import object_view
from hearth.answers.data.json_records import (
    NoRecords,
    Records,
    empty_lists,
    find_records,
    weight,
)
from hearth.answers.data.json_rows import RowsReply, asked_fields, rows_view
from hearth.answers.data.xml_lists import harmonized
from hearth.reading.continuation import next_read, save_call
from hearth.structured.fields import Question, matching_reply
from hearth.structured.json_terms import Ask
from hearth.structured.shape import MAX_ROWS, PREVIEW_CHARS, at_path, preview
from hearth.structured.tree import Data, Path, exact_path, parse, requested_path
from hearth.tools.caller import (
    arg,
    command,
    data_body,
    save_step,
    scrape_step,
    sizing,
    words,
)

# Short JSON responses often contain only a handful of complete records.
_SMALL_JSON_CHARS = 8 * 1024
_OTHER_ROOM = 80  # the least room worth laying out another list of records in
EMPTY = "The source answered with an empty list: no record matched this request."


def _raw_step() -> str:
    if sizing():
        return "Use save_to (CLI: -o) for all data, or omit query and set offset=0 to page."
    if command() != "scrape":
        return "Get all data with " + save_step("p.md", "hearth scrape URL -o FILE") + "."
    return (
        f"Use {save_call('p.md')} for all data, or omit {arg('query')} "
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
            return _field_view(value, found, query, limit, at, objects=False, start=offset or 0)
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
        return _asked(value, found, query, limit, at, offset or 0)
    if isinstance(found, Records):
        single = _single(found, value, limit, None) if not offset else None
        return single or _rows(found, value, limit, offset or 0, None)
    # An empty list under a records name in a document that is not a result is one field.
    empties = empty_lists(value) if offset is None else ()
    if offset is not None or (len(text) <= min(limit, PREVIEW_CHARS) and not empties):
        return None
    return _whole(value, text, limit, empties)


def _whole(value: Data, text: str, limit: int, empties: tuple[Path, ...] = ()) -> DataReply | None:
    """A document without records: its fields by path, or the shape when too irregular."""
    note = " ".join(f"{dotted(path)} is an empty list." for path in empties)
    room = limit - len(note) - 1 if note else limit
    said = frozenset(".".join(map(str, path)) for path in empties)
    if isinstance(value, dict) and (view := object_view(value, room, None, None, said)):
        body = "\n".join(filter(None, (view.body, note)))
        return DataReply("Fields by path:", body, _object_footer(view.example))
    small = len(text) <= _SMALL_JSON_CHARS and _few(value)
    if small and len(text) <= limit and not note:
        return None
    shape = preview(value, room, show_values=small)
    return DataReply("Data shape:", "\n".join(filter(None, (shape, note))))


def _few(value: Data) -> bool:
    collections = value.values() if isinstance(value, dict) else (value,)
    return all(not isinstance(items, list) or len(items) <= MAX_ROWS for items in collections)


def _asked(
    value: Data, found: Records | NoRecords | None, query: str, limit: int, at: datetime, start: int
) -> DataReply:
    """A question that only names fields orders the view; one that picks records selects.

    An identifier, a quoted value, a glob, a date window or a record named whole keeps the
    selection reply (docs/DESIGN.md section 8, Structured reads). It answers in one reply,
    so an offset that would page it is refused, not ignored.
    """
    view = _field_view(value, found, query, limit, at, objects=True, start=start)
    if view:
        return view
    if start:
        return _not_paged(start)
    return DataReply(*matching_reply(value, query, limit, at))


def _not_paged(start: int) -> DataReply:
    said = (
        f"{arg('offset', start)} is not used: a question that picks records by a value, an "
        "identifier or a name answers in one reply, with no pages. Ask it again without "
        f"{arg('offset')}."
    )
    return DataReply("Not paged:", said)


def _field_view(
    value: Data,
    found: Records | NoRecords | None,
    query: str,
    limit: int,
    at: datetime,
    *,
    objects: bool,
    start: int = 0,
) -> DataReply | None:
    """The rows or fields view led by the fields a question names; None when it picks records.

    `start` is the offset of a continuation: the same fields over the next records in order.
    """
    if exact_path(query) or (isinstance(value, dict) and query.strip() in value):
        return None
    q = Question.parse(query, at, value)
    if q.identifiers or q.literals or q.patterns or q.date.active or not q.words:
        return None
    ask = Ask.of(q.words, q.names, query)
    if isinstance(found, Records) and (named := asked_fields(found, ask)):
        # A record whose name the question spells out is a lookup, wherever it sits: the
        # selection reads it, as it does a quoted name (2026-12-20: one title at record
        # 2,095 cost four replies, 98,146 characters; quoted it cost 491).
        if picks_by_name(found, q, named):
            return None
        single = _single(found, value, limit, ask) if objects and not start else None
        return single or _rows(found, value, limit, start, ask, data_body(xml=not objects))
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
    info = facts(value, found.path, len(found.items))
    if start and start >= len(found.items):
        past = (
            f"{arg('offset', start)} is past the last record: {where} holds {len(found.items):,}."
        )
        return DataReply("Records:", " ".join(filter(None, (past, lists_note(info.lists)))), body)
    reply, shown = _rows_text(found, info, limit, start, ask)
    if reply.next_offset is not None:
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
    elif ask:
        step = (
            f"Omit {arg('query')} to list the records in order; " if command() == "scrape" else ""
        )
    else:
        step = ""
    if reply.unranked_from is not None:
        step = _unranked(found, reply.unranked_from, start) + step
    label = "Records, one line each, the asked fields first:" if ask else "Records, one line each:"
    return DataReply(label, shown, step + body)


def _unranked(found: Records, beyond: int, start: int) -> str:
    return (
        f"Only records {start:,}-{beyond - 1:,} of {len(found.items):,} were ranked; "
        f"{arg('offset', beyond)} reads the rest in order. "
    )


def _rows_text(
    found: Records, info: Facts, limit: int, start: int, ask: Ask | None
) -> tuple[RowsReply, str]:
    """The rows' lines and the other lists beside them, within `limit`."""
    # The note naming the other lists keeps its room whatever the rows take.
    reserve = len(lists_note(info.lists)) + 1 if info.lists else 0
    reply = rows_view(found, info, limit - reserve, start, ask)
    if reply.retry_chars is not None:
        reply = replace(reply, retry_chars=reply.retry_chars + reserve)
    text = _with_lists(reply.body, info.lists, limit, start) if reply.body else reply.body
    return reply, text


def _with_lists(text: str, lists: tuple[OtherList, ...], limit: int, start: int) -> str:
    """The other lists beside the records: a small list of records is shown, any other named.

    docs/DESIGN.md section 8: nothing is dropped silently. A later page of the first list
    only names them: they were shown with its first page.
    """
    parts, left = [text], list(lists)
    for other in lists if not start else ():
        rest = [item for item in left if item is not other]
        room = limit - len("\n".join(parts)) - 1 - (len(lists_note(rest)) + 1 if rest else 0)
        # A list that cannot fit is named without the work of laying it out.
        if not other.records or room < _OTHER_ROOM or weight(other.items) > room * 3:
            continue
        reply = rows_view(Records(other.path, other.items), Facts(), room, 0, None)
        if reply.shown == len(other.items) and not reply.body.endswith("…"):
            parts.append(reply.body)
            left = rest
    if left:
        parts.append(lists_note(left))
    return "\n".join(parts)


def _single(found: Records, value: Data, limit: int, ask: Ask | None) -> DataReply | None:
    """A lone large record reads better as its fields by path than as one capped line."""
    item = found.items[0]
    if len(found.items) != 1 or not isinstance(item, dict) or weight(item) <= PREVIEW_CHARS:
        return None
    info = facts(value, found.path, 1)
    note = lists_note(info.lists)
    room = limit - len(info.source) - len(info.paging) - len(note) - 3
    view = object_view(item, room, ask, (*found.path, 0))
    if view is None:
        return None
    lead = " ".join(filter(None, (info.source, info.paging)))
    body = "\n".join(filter(None, (lead, view.body, note)))
    label = "The only record, fields by path" + (", the asked ones first:" if ask else ":")
    # In a record list, offset counts records, so the footer offers no raw paging here.
    return DataReply(label, body, _object_footer(view.example, raw=False))


def _empty(value: Data, found: NoRecords) -> DataReply:
    info = facts(value, found.path, 0)
    where = f" ({dotted(found.path)})" if found.path else ""
    body = EMPTY.replace("empty list:", f"empty list{where}:")
    footer = "Check the request's filters (spelling, letter case, dates) before concluding "
    footer += "that no such record exists."
    note = lists_note(info.lists)
    said = " ".join(filter(None, (body, info.source, info.paging, note)))
    return DataReply("No records.", said, footer)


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
