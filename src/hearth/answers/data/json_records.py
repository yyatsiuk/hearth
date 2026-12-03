"""Find a JSON document's records: the list of objects that holds most of it."""

from collections.abc import Iterator
from dataclasses import dataclass

from hearth.answers.data.dates import key_words
from hearth.answers.data.json_cells import NAMING_KEYS, cut, dotted, scalar_text
from hearth.answers.data.tree import Data, Number, Path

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
_COUNT_KEYS = {
    "count",
    "found",
    "hitcount",
    "nbhits",
    "numfound",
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
_PAGING_KEYS = {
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
_CONTROL_CHARS = 300  # a cursor is useless when cut; longer ones are named by path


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


def _is_records(value: Data) -> bool:
    items = [item for item in value if item is not None] if isinstance(value, list) else []
    return bool(items) and all(isinstance(item, dict) for item in items)


def _envelope(value: Data, path: Path = ()) -> Iterator[tuple[Path, Data]]:
    """Each value reached through envelope objects, including list members of a root pair."""
    if isinstance(value, dict) and len(value) <= _RECORDS_ENVELOPE_FIELDS and len(path) < _DEPTH:
        for key, child in value.items():
            yield (*path, key), child
            yield from _envelope(child, (*path, key))
    elif isinstance(value, list) and not path and len(value) <= 3 and not _is_records(value):
        # World Bank style: [paging metadata, [records]].
        for index, child in enumerate(value):
            yield (index,), child
            yield from _envelope(child, (index,))


def _describes(value: dict[str, Data]) -> bool:
    return any(
        key.casefold() in _DESCRIBING and not isinstance(child, (dict, list))
        for key, child in value.items()
    )


def _wrapped(value: Data, path: Path) -> bool:
    """Whether every object around the list at `path` is an envelope, not a record."""
    named = _named(path, _RECORD_KEYS)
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
    if _is_records(value):
        assert isinstance(value, list)
        return Records((), value)
    if value == []:
        return NoRecords(())
    found = [(path, child) for path, child in _envelope(value) if isinstance(child, list)]
    lists = [
        (weight(child), path, child)
        for path, child in found
        if _is_records(child) and _wrapped(value, path)
    ]
    # A list under a records name is the records whatever the metadata beside it weighs:
    # OpenAlex's 463-character API-key notice outweighed two small author records, and the
    # third member of a batch came back as raw JSON (2026-11-26 research re-run).
    named = [entry for entry in lists if _named(entry[1], _RECORD_KEYS)]
    if named or lists:
        size, path, items = max(named or lists, key=lambda entry: entry[0])
        # Otherwise the records are the one list that holds most of the document.
        if named or size * 2 > weight(value):
            assert isinstance(items, list)
            return Records(path, items)
        return None
    empty = [path for path, child in found if child == [] and _named(path, _RECORD_KEYS)]
    return NoRecords(empty[0]) if empty else None


def _named(path: Path, keys: set[str]) -> bool:
    name = path[-1] if path and isinstance(path[-1], str) else ""
    return "".join(key_words(name)) in keys


def _parent_named(path: Path, keys: set[str]) -> bool:
    # Elasticsearch: hits.total.value.
    return bool(path) and path[-1] == "value" and _named(path[:-1], keys)


def facts(value: Data, records: Path) -> tuple[str, str, tuple[str, ...]]:
    """The source's total, its paging controls, and the other fields beside the records."""
    totals: list[str] = []
    paging: list[str] = []
    others: list[str] = []
    for path, child in _envelope(value):
        if path[: len(records)] == records or isinstance(child, (dict, list)):
            continue
        label = dotted(path).removeprefix("$.").removeprefix("$")
        if child is None or child == "":
            continue
        text = scalar_text(child)
        if (_named(path, _COUNT_KEYS) or _parent_named(path, _COUNT_KEYS)) and text.isdecimal():
            totals.append(f"{int(text):,} ({label})")
            continue
        if _named(path, _PAGING_KEYS):
            if len(text) > _CONTROL_CHARS:
                text = f"{len(text):,} characters; query $.{label} for it"
            paging.append(f"{label} {text}")
            continue
        others.append(label)
    total = f"The source reports {', '.join(totals)} in all." if totals else ""
    controls = f"Paging: {', '.join(paging)}." if paging else ""
    return total, controls, tuple(others)


def beside(others: tuple[str, ...], size: int = 240) -> str:
    """Names of the other fields beside the records, nested groups counted, within `size`."""
    groups: dict[str, int] = {}
    for name in others:
        parts = name.split(".")
        key = ".".join(parts[:2]) + ".*" if len(parts) > 2 else name
        groups[key] = groups.get(key, 0) + 1
    names = [f"{key} ({count})" if count > 1 else key for key, count in groups.items()]
    if not names:
        return ""
    kept: list[str] = []
    for name in names:
        if len("Beside the records: ") + len(", ".join([*kept, name])) + 12 > size:
            break
        kept.append(name)
    left = len(names) - len(kept)
    tail = f" (+{left:,} more)" if left else ""
    return cut("Beside the records: " + ", ".join(kept) + tail + ".", size)
