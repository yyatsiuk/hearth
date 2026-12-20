"""Find a JSON document's records: the list of objects that holds most of it."""

from collections.abc import Iterator
from dataclasses import dataclass

from hearth.answers.data.json_cells import NAMING_KEYS
from hearth.structured.dates import key_words
from hearth.structured.tree import Data, Number, Path

# An object with more fields than this is a record, not an envelope around one: Crossref's
# work has 44 fields beside its 73 references (2026-11-26, api.crossref.org/works/<doi>).
_ENVELOPE_FIELDS = 12
# Under a records name (`hits`, `results`) an envelope may carry more metadata: Algolia's
# search answer has 13 fields beside its hits.
_RECORDS_ENVELOPE_FIELDS = 24
_DEPTH = 4
# A field that describes the object itself: such an object is a record, not an envelope,
# even with one long list ({title, abstract, authors: [...]}).
_DESCRIBING = {*NAMING_KEYS, "description", "abstract", "summary"}
# Names under which APIs return their records; an empty list there means no record matched.
_RECORD_KEYS = {
    "data",
    "docs",
    "elements",
    "entries",
    "features",
    "hits",
    "items",
    "list",
    "notes",
    "objects",
    "records",
    "result",
    "results",
    "rows",
    "value",
    "works",
    # XML repeats one element per record: Atom's entry, RSS's item, a sitemap's url.
    "doc",
    "entry",
    "hit",
    "item",
    "record",
    "row",
    "sitemap",
    "url",
}
# The source's own total (OpenAlex meta.count, Crossref total-results, Socrata resultSetSize).
COUNT_KEYS = {
    "count",
    "found",
    "hitcount",
    "nbhits",
    "numfound",
    "odatacount",
    "recordcount",
    "resultcount",
    "resultsetsize",
    "total",
    "totalcount",
    "totalelements",
    "totalhits",
    "totalitems",
    "totalrecords",
    "totalresults",
    "totalsize",
}
# The controls a source names for the next page.
PAGING_KEYS = {
    "after",
    "continuationtoken",
    "currentpage",
    "cursor",
    "itemsperpage",
    "lastpage",
    "limit",
    "next",
    "nextcursor",
    "nextcursormark",
    "nextlink",
    "nextpage",
    "nextpagetoken",
    "nexttoken",
    "nexturl",
    "odatanextlink",
    "offset",
    "page",
    "pagenumber",
    "pages",
    "pagesize",
    "pagetoken",
    "perpage",
    "scrollid",
    "skip",
    "start",
    "startindex",
    "totalpages",
}


@dataclass(frozen=True, slots=True)
class Records:
    path: Path
    items: list[Data]


@dataclass(frozen=True, slots=True)
class NoRecords:
    path: Path


def weight(value: Data) -> int:
    """About the characters of the value's compact JSON, without building the string."""
    total, pending = 0, [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            total += 2 + sum(len(key) + 4 for key in item)
            pending.extend(item.values())
        elif isinstance(item, list):
            total += 2 + len(item)
            pending.extend(item)
        elif isinstance(item, str):
            total += len(item) + 2
        else:
            total += len(item.raw) if isinstance(item, Number) else 4
    return total


def is_records(value: Data) -> bool:
    items = [item for item in value if item is not None] if isinstance(value, list) else []
    return bool(items) and all(isinstance(item, dict) for item in items)


def envelope(value: Data, path: Path = ()) -> Iterator[tuple[Path, Data]]:
    """Each value reached through envelope objects, including list members of a root pair."""
    if opens(value, path):
        assert isinstance(value, dict)
        for key, child in value.items():
            yield (*path, key), child
            yield from envelope(child, (*path, key))
    elif isinstance(value, list) and not path and len(value) <= 3 and not is_records(value):
        # World Bank style: [paging metadata, [records]].
        for index, child in enumerate(value):
            yield (index,), child
            yield from envelope(child, (index,))


def opens(value: Data, path: Path) -> bool:
    """Whether `envelope` looks inside the object `value` at `path`."""
    return isinstance(value, dict) and len(value) <= _RECORDS_ENVELOPE_FIELDS and len(path) < _DEPTH


def _describes(value: dict[str, Data]) -> bool:
    return any(
        key.casefold() in _DESCRIBING and not isinstance(child, (dict, list))
        for key, child in value.items()
    )


def _wrapped(value: Data, path: Path) -> bool:
    """Whether every object around the list at `path` is an envelope, not a record."""
    named = named_as(path, _RECORD_KEYS)
    limit = _RECORDS_ENVELOPE_FIELDS if named else _ENVELOPE_FIELDS
    parent = value
    for key in path:
        if isinstance(parent, dict) and isinstance(key, str):
            if len(parent) > limit or (not named and _describes(parent)):
                return False
            parent = parent[key]
        elif isinstance(parent, list) and isinstance(key, int):
            parent = parent[key]
    return True


def find_records(value: Data) -> Records | NoRecords | None:
    if is_records(value):
        assert isinstance(value, list)
        return Records((), value)
    if value == []:
        return NoRecords(())
    found = [(path, child) for path, child in envelope(value) if isinstance(child, list)]
    lists = [
        (weight(child), path, child)
        for path, child in found
        if is_records(child) and _wrapped(value, path)
    ]
    # A list under a records name is the records whatever the metadata beside it weighs:
    # OpenAlex's 463-character API-key notice outweighed two small author records, and the
    # third member of a batch came back as raw JSON (2026-11-26 research re-run).
    named = [entry for entry in lists if named_as(entry[1], _RECORD_KEYS)]
    if named or lists:
        size, path, items = max(named or lists, key=lambda entry: entry[0])
        # Otherwise the records are the one list that holds most of the document.
        if named or size * 2 > weight(value):
            assert isinstance(items, list)
            return Records(path, items)
        return None
    empty = [
        path
        for path, child in found
        if child == [] and named_as(path, _RECORD_KEYS) and _empty_result(value, path)
    ]
    return NoRecords(empty[0]) if empty else None


def empty_lists(value: Data) -> tuple[Path, ...]:
    """Empty lists under records names in a document that is not an empty result.

    `{"title": ..., "notes": []}` is a record whose child is empty; nothing was searched.
    """
    return tuple(
        path
        for path, child in envelope(value)
        if child == [] and named_as(path, _RECORD_KEYS) and not _empty_result(value, path)
    )


# Words in the name of a part of a search answer that describes the answer, not a thing it
# found: `_links`, `request_params`, `responseHeader`, `_shards`.
_BOOKKEEPING = {
    "aggregations",
    "aggs",
    "debug",
    "errors",
    "facet",
    "facets",
    "header",
    "headers",
    "info",
    "links",
    "messages",
    "meta",
    "metadata",
    "notices",
    "pagination",
    "paging",
    "params",
    "parameters",
    "query",
    "request",
    "shards",
    "stats",
    "status",
    "suggestions",
    "timing",
    "warnings",
}
# Scalars only a search answer carries: whether it worked, how long it took, the words asked,
# whether more is coming.
_ECHOES = {
    "hasmore",
    "hasnext",
    "incompleteresults",
    "ok",
    "q",
    "qtime",
    "query",
    "quotamax",
    "quotaremaining",
    "search",
    "success",
    "timedout",
    "took",
}
_CONTROLS = COUNT_KEYS | PAGING_KEYS


def _flat(key: str | int) -> str:
    return "".join(key_words(key)) if isinstance(key, str) else ""


def _kept(value: Data, depth: int = 3) -> bool:
    """Whether `value` holds a thing: a describing field or a list of objects."""
    if isinstance(value, dict):
        return _describes(value) or (
            depth > 0 and any(_kept(child, depth - 1) for child in value.values())
        )
    return is_records(value)


def _controls(value: Data, depth: int = 3) -> bool:
    """Whether a total or a paging control sits in `value`."""
    if not isinstance(value, dict) or depth < 0:
        return False
    return any(
        _flat(key) in _CONTROLS or _controls(child, depth - 1) for key, child in value.items()
    )


def _signal(key: str | int, child: Data) -> bool:
    """Whether a field says its document is a search answer: a total, paging, links, an echo."""
    flat = _flat(key)
    if isinstance(child, (dict, list)):
        named = bool(set(key_words(key) if isinstance(key, str) else ()) & _BOOKKEEPING)
        return bool(child) and (named or flat in _CONTROLS or _controls(child))
    # OData answers carry `@odata.context` beside their `value`.
    return flat in _CONTROLS or flat in _ECHOES or flat.startswith("odata")


def _bookkeeping(key: str | int, child: Data) -> bool:
    """Whether a field beside an empty list says something about the answer, not a thing."""
    if not isinstance(child, (dict, list)) or not child:
        return True
    return not _kept(child) and _signal(key, child)


def _empty_result(value: Data, path: Path) -> bool:
    """Whether the empty list at `path` is the whole answer of a search.

    The objects around it must be envelopes, nothing beside it may be a thing, and the
    document must show it is a result: a total, a paging control, links, a search echo, or
    nothing else at all (`{"results": []}`). `{"id": "R-402", "title": ..., "notes": []}` and
    `{"product": {...}, "history": {"entries": []}}` hold records with an empty child
    (2026-12-19 review): "no record matched this request" would be false there.
    """
    parent: Data = value
    blank, evident = True, False
    for key in path:
        if isinstance(parent, dict) and isinstance(key, str):
            if len(parent) > _RECORDS_ENVELOPE_FIELDS or _describes(parent):
                return False
            around = [(name, child) for name, child in parent.items() if name != key]
            parent = parent[key]
        elif isinstance(parent, list) and isinstance(key, int):
            around = [("", child) for index, child in enumerate(parent) if index != key]
            parent = parent[key]
        else:
            return False
        if not all(_bookkeeping(name, child) for name, child in around):
            return False
        blank = blank and all(not child for _, child in around)
        evident = evident or any(_signal(name, child) for name, child in around)
    return blank or evident


def named_as(path: Path, keys: set[str]) -> bool:
    name = path[-1] if path and isinstance(path[-1], str) else ""
    return "".join(key_words(name)) in keys
