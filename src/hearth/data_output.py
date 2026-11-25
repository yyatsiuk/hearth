"""Project structured records, preserving source paths and array order."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from itertools import islice

from hearth.data_dates import QUOTED, DateRequest, date_field, key_words, name_field, request
from hearth.data_tree import (
    Array,
    Data,
    Field,
    Number,
    Path,
    address,
    compact,
    exact_path,
    fields,
    parse,
    project,
    resolve_path,
)
from hearth.json_preview import few_records, sample_rows
from hearth.search.features import tokens

_GLOB = re.compile(r"[\w.-]*\*[\w.*?/-]+|[\w.-]+\*")
# An intact version, dated key or code can identify a record even without quotes.
_COMPOUND = re.compile(r"(?<![\w./:+-])[\w]+(?:[./:+-][\w]+)+(?![\w/+-]|[.:][\w./:+-])")
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_HELPERS = {
    "all",
    "also",
    "can",
    "each",
    "every",
    "find",
    "give",
    "include",
    "including",
    "list",
    "match",
    "matching",
    "only",
    "record",
    "return",
    "show",
    "their",
    "which",
}
_IDENTITY = {"id", "name", "title", "label", "key"}
_MAX_ROWS = 20
_MAX_FIELD_CHARS = 900
_PREVIEW_CHARS = 2400
# Short JSON responses often contain only a handful of complete records.
_SMALL_JSON_CHARS = 8 * 1024


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "ics")):
        return word[:-1]
    return word


def _words(value: str) -> frozenset[str]:
    return frozenset(_singular(w) for w in key_words(value))


@dataclass(frozen=True, slots=True)
class Question:
    words: frozenset[str]
    literals: tuple[str, ...]
    patterns: tuple[str, ...]
    date: DateRequest
    identifiers: frozenset[str]
    unquoted: str

    @classmethod
    def parse(cls, query: str, fetched_at: datetime, tree: Data) -> "Question":
        date = request(query, fetched_at, tree)
        quoted = tuple(a or b for a, b in QUOTED.findall(date.query))
        globs = tuple(p for p in quoted if "*" in p or "?" in p)
        unquoted = QUOTED.sub(" ", date.query)
        patterns = tuple(dict.fromkeys((*globs, *_GLOB.findall(unquoted))))[:12]
        plain = date.query
        for pattern in patterns:
            plain = plain.replace(pattern, " ")
        parts = " ".join(key_words(plain))
        words = frozenset(_singular(w) for w in tokens(parts))
        unquoted = QUOTED.sub(" ", plain)
        # Leave ordinary decimal quantities eligible for lexical matching.
        identifiers = frozenset(
            value.casefold()
            for value in (
                *_COMPOUND.findall(unquoted),
                *(p for p in quoted if _COMPOUND.fullmatch(p)),
            )
            if any(c.isdecimal() for c in value) and not value.replace(".", "", 1).isdecimal()
        )
        return cls(
            words - _HELPERS,
            tuple(p.casefold() for p in quoted if p not in globs)[:12],
            patterns,
            date,
            identifiers,
            unquoted.casefold(),
        )


@dataclass(frozen=True, slots=True)
class Match:
    keys: frozenset[str] = frozenset()
    values: frozenset[str] = frozenset()
    literals: frozenset[str] = frozenset()
    globs: frozenset[str] = frozenset()
    mentions: frozenset[str] = frozenset()
    exact: frozenset[str] = frozenset()
    identifiers: frozenset[str] = frozenset()

    def __or__(self, other: "Match") -> "Match":
        return Match(
            self.keys | other.keys,
            self.values | other.values,
            self.literals | other.literals,
            self.globs | other.globs,
            self.mentions | other.mentions,
            self.exact | other.exact,
            self.identifiers | other.identifiers,
        )

    @property
    def rank(self) -> tuple[int, int, int, int, int, int]:
        return (
            len(self.identifiers),
            len(self.exact),
            len(self.globs),
            len(self.literals),
            len(self.values),
            len(self.keys | self.mentions),
        )


def _match(field: Field, q: Question) -> Match:
    key = _words(" ".join(field.path))
    value = field.value
    if isinstance(value, Number):
        value = value.raw
    if not isinstance(value, str):
        return Match(keys=key & q.words)
    literal = value.casefold()
    probes = frozenset(
        phrase
        for phrase in q.literals
        if literal == phrase or (len(phrase.split()) > 1 and phrase in literal)
    )
    complete = literal in q.literals or (
        1 < len(literal) <= 90
        and bool(
            re.search(
                r"(?<![\w./-])" + re.escape(literal) + r"(?![\w/-]|\.[\w./-])",
                q.unquoted,
            )
        )
    )
    if complete:
        probes |= frozenset({literal})
    elif field.path and field.path[-1] in _IDENTITY and not re.search(r"[\s:/]", literal):
        # A query for the latest "bookworm" can match a component of a record name.
        probes |= q.words.intersection(re.findall(r"[^\W_]+", literal))
    elif q.date.name_number and name_field(field.path) and q.date.name_number in _words(literal):
        probes |= q.words & _words(literal)
    globs = frozenset(p for p in q.patterns if fnmatchcase(literal, p.casefold()))
    # A long description can supply evidence, but one incidental word in it must not act
    # like a record identifier. Keep that match as field evidence only.
    matches = _words(value) & q.words if "://" not in value else frozenset()
    exact = (
        frozenset({literal})
        if complete and isinstance(field.value, str) and literal != q.date.name_number
        else frozenset()
    )
    return Match(
        keys=key & q.words,
        values=matches if len(value) <= 90 else frozenset(),
        literals=probes,
        globs=globs,
        mentions=matches if len(value) > 90 else frozenset(),
        exact=exact,
        identifiers=exact
        if name_field(field.path) or literal in q.identifiers or literal in q.literals
        else frozenset(),
    )


@dataclass(frozen=True, slots=True)
class Row:
    path: Path
    leaves: list[Field]
    hits: list[Match]
    children: tuple["Group", ...]
    direct: Match
    match: Match

    def rank(self, *, dated: bool) -> tuple[int, ...]:
        # The record bearing an identifier outranks a sibling that only references
        # it from a nested list, such as another edition's related identifiers.
        return (len(self.direct.identifiers), *self.match.rank[: 4 if dated else 5])


@dataclass(frozen=True, slots=True)
class Group:
    path: Path
    total: int
    rows: tuple[Row, ...]
    match: Match
    temporal: bool
    date_path: tuple[str, ...] | None


def _union(matches: Iterator[Match]) -> Match:
    result = Match()
    for match in matches:
        result |= match
    return result


def _row(path: Path, leaves: list[Field], arrays: list[Array], q: Question) -> Row:
    hits = [_match(field, q) for field in leaves]
    children = tuple(_group(array, q) for array in arrays)
    direct = _union(iter(hits))
    return Row(path, leaves, hits, children, direct, direct | _union(g.match for g in children))


def _group(array: Array, q: Question) -> Group:
    paths = [(*array.path, i) for i in range(len(array.items))]
    contents = [fields(value, path) for value, path in zip(array.items, paths, strict=True)]
    # An envelope such as [metadata, records] passes dates through to the record
    # array. The metadata's update time cannot date the sibling list as a record.
    dated = (
        date_field([leaves for leaves, _ in contents], q.date)
        if not any(isinstance(item, list) for item in array.items)
        else None
    )
    name = array.path[-1] if array.path and isinstance(array.path[-1], str) else ""
    label = _words(name)
    scope = label if label <= q.words else frozenset()
    child_query = replace(
        q,
        words=q.words - scope,
        date=DateRequest(q.date.query, name_number=q.date.name_number) if dated else q.date,
    )
    rows = [_row(path, *contents[i], child_query) for i, path in enumerate(paths)]
    if dated:
        direct = [row for row in rows if row.direct.identifiers]
        named = direct or [row for row in rows if row.match.identifiers]
        # An exact identity remains the target even if that record's date is out of range.
        rows = [
            row
            for row in named or rows
            if (when := dated[1][int(row.path[-1])]) is not None and q.date.includes(when)
        ]
    rank = max((row.rank(dated=bool(dated)) for row in rows), default=())
    # Use the strongest value selectors in this collection. If the caller named several
    # alternatives, keep ties. Field and container names can select a collection by themselves.
    eligible = [
        row
        for row in rows
        if row.rank(dated=bool(dated)) == rank and (scope or dated or any(row.match.rank))
    ]
    if dated and q.date.latest:
        eligible.sort(
            key=lambda row: dated[1][int(row.path[-1])] or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        eligible = eligible[: q.date.latest]
    match = Match(keys=scope) | _union(row.match for row in eligible)
    # A date constraint alone may identify a feed. With topical words, the feed still
    # needs evidence, even when its requested window happens to be empty.
    temporal = bool(dated and (not q.words or scope or any(row.match.rank for row in rows)))
    return Group(
        array.path, len(array.items), tuple(eligible), match, temporal, dated[0] if dated else None
    )


def _chosen_fields(row: Row, date_path: tuple[str, ...] | None, *, broad: bool) -> list[Field]:
    exact = frozenset().union(
        *(
            _words(field.path[-1])
            for field, hit in zip(row.leaves, row.hits, strict=True)
            if field.path and _words(field.path[-1]) <= hit.keys
        )
    )
    selected = []
    for field, hit in zip(row.leaves, row.hits, strict=True):
        key = field.path[-1] if field.path else ""
        own = _words(key)
        matching_key = bool(hit.keys and (own <= hit.keys or hit.keys - exact))
        if (
            broad
            or not field.path
            or matching_key
            or hit.literals
            or hit.globs
            or hit.values
            or (hit.mentions and not exact)
            or field.path == date_path
            or (key in _IDENTITY and len(field.path) == 1)
            or (date_path and set(key_words(key)) & {"date", "started", "resolved", "published"})
        ):
            selected.append(field)
    return selected


def _record(row: Row, limit: int, date_path: tuple[str, ...] | None, broad: bool) -> str:
    chosen = _chosen_fields(row, date_path, broad=broad)
    name = address(row.path)
    fitting = [
        field for field in chosen if len(compact(field.value)) <= min(_MAX_FIELD_CHARS, limit)
    ]
    if fitting and len(fitting) == len(chosen):
        line = f"{name} {compact(project(fitting))}"
        if len(line) <= limit:
            return line
    # Do not slice a value, number, or object. Drop whole fields and identify the projection.
    tail = " (fields omitted)"
    kept: list[Field] = []
    requested = [field for field, hit in zip(row.leaves, row.hits, strict=True) if any(hit.rank)]
    for field in sorted(fitting, key=lambda f: (f.path != date_path, f not in requested)):
        trial = [*kept, field]
        if len(name) + len(compact(project(trial))) + len(tail) + 1 <= limit:
            kept.append(field)
    return f"{name} {compact(project([f for f in chosen if f in kept]))}{tail}" if kept else ""


def _group_text(group: Group, q: Question, limit: int) -> str:
    name = address(group.path)
    note = ""
    if group.temporal and group.date_path is not None:
        note = " " + q.date.note(address(group.date_path).removeprefix("$.").removeprefix("$"))
    count = f" of {group.total:,} items." + note
    overhead = len(name) + len(count) + len(f"{group.total:,}") + 3
    room = limit - overhead
    if room < 0:
        return ""
    picked: list[tuple[int, str]] = []
    for row in sorted(group.rows, key=lambda r: r.match.rank, reverse=True):
        # A nested collection must use the same parent row as the fields above it.
        value = _row_text(row, q, room, group.date_path, broad=not row.match.keys)
        if value:
            picked.append((int(row.path[-1]), value))
            room -= len(value) + 1
        if len(picked) == _MAX_ROWS or room <= 0:
            break
    matched = f" {len(group.rows):,} matched."
    if len(picked) < len(group.rows):
        # Make room for the match count without cutting any record mid-field.
        room -= len(matched)
        while picked and room < 0:
            room += len(picked.pop()[1]) + 1
        if room >= 0:
            count += matched
    return "\n".join((f"{name}: {len(picked):,}{count}", *(v for _, v in sorted(picked))))


def _row_text(
    row: Row,
    q: Question,
    limit: int,
    date_path: tuple[str, ...] | None,
    *,
    broad: bool,
) -> str:
    direct = row.direct
    groups = [
        group
        for group in row.children
        if group.temporal
        or (
            group.rows
            and (
                group.match.globs
                or group.match.literals
                or group.match.values - direct.values
                or group.match.keys - direct.keys
                or (group.match.mentions - direct.mentions and not direct.keys)
            )
        )
    ]
    # When a root contains many lists (e.g. a feed next to a history), take lists with
    # evidence in their records before lists found only by their container name.
    groups.sort(key=lambda g: g.match.rank, reverse=True)
    lines = []
    group_keys = frozenset().union(*(g.match.keys for g in groups))
    # A feed's own name should not distract from the names asked for in its records.
    speak = row.path or not groups or direct.keys - group_keys or direct.literals or direct.globs
    if (
        speak
        and (any(direct.rank) or row.path or broad)
        and (line := _record(row, limit, date_path, broad))
    ):
        lines.append(line)
        limit -= len(line) + 1
    for group in groups:
        if section := _group_text(group, q, limit):
            lines.append(section)
            limit -= len(section) + 1
    return "\n".join(lines)


def _shape(value: Data, path: Path, limit: int, *, show_values: bool) -> Iterator[str]:
    name = address(path)
    if isinstance(value, list):
        preview = compact(value[0]) if value else ""
        partial = False
        sample_limit = min(limit // 2, _MAX_FIELD_CHARS) - len(name) - len("[0] ") - 18
        if value and len(preview) > sample_limit and isinstance(value[0], dict):
            sample: list[Field] = []
            candidates, _ = fields(value[0], (*path, 0))
            # Keep a readable first record even when it owns a long list or description.
            for field in candidates[:12]:
                if len(compact(project([*sample, field]))) <= sample_limit:
                    sample.append(field)
            if sample:
                preview = compact(project(sample))
                partial = True
        line = f"{name}[0] {preview}"
        shown = bool(preview and len(line) <= min(limit // 2, _MAX_FIELD_CHARS))
        yield f"{name}: {int(shown)} of {len(value):,} items" + (" (sample)" if shown else "")
        if shown:
            yield line + (" (sample fields)" if partial else "")
        if (not shown or partial) and value and isinstance(value[0], dict):
            yield from _shape(value[0], (*path, 0), limit, show_values=show_values)
    elif isinstance(value, dict):
        keys = ", ".join(compact(key) for key in list(value)[:20])
        omitted = len(value) - 20
        if omitted > 0:
            keys += f" (+{omitted:,} more)"
        if keys:
            yield f"{name}: keys {keys}"
        if len(path) < 3:
            for key, child in value.items():
                if show_values or isinstance(child, (dict, list)):
                    yield from _shape(child, (*path, key), limit, show_values=show_values)
    elif len(line := f"{name} {compact(value)}") <= limit:
        yield line


def _preview(value: Data, limit: int, *, show_values: bool = False) -> str:
    limit = min(limit, _PREVIEW_CHARS)
    lines = []
    for line in _shape(value, (), limit, show_values=show_values):
        if len(line) <= limit:
            lines.append(line)
            limit -= len(line) + 1
        if limit <= 0:
            break
    return "\n".join(lines)


def _at_path(value: Data, path: Path, limit: int) -> tuple[str, str]:
    found = resolve_path(value, path)
    if found is None:
        return "Path not found. Data shape:", _preview(value, limit)
    (cell,) = found
    name = address(path)
    line = f"{name} {compact(cell)}"
    if len(line) <= limit:
        return "Value at requested path.", line
    limit = min(limit, _PREVIEW_CHARS)
    # Keep source addresses on bounded values from an oversized object or list.
    # A key outline alone cannot establish any of the values beneath it.
    lines = []
    room = limit
    for field_path, item in islice(_sample_values(cell, path), 100):
        prefix = address(field_path) + " "
        literal = compact(item)
        if len(prefix) + len(literal) > room and isinstance(item, str):
            size = min(len(item), max(0, room - len(prefix) - 3))
            while size and len(literal := compact(item[:size]) + "…") + len(prefix) > room:
                size //= 2
            if not size:
                continue
        if len(prefix) + len(literal) <= room:
            lines.append(prefix + literal)
            room -= len(lines[-1]) + 1
        if len(lines) == _MAX_ROWS or room < 5:
            break
    return "Requested value (partial).", "\n".join(lines)


def _sample_values(value: Data, path: Path) -> Iterator[tuple[Path, Data]]:
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from _sample_values(child, (*path, key))
    elif isinstance(value, list) and value:
        for i, child in enumerate(value):
            yield from _sample_values(child, (*path, i))
    else:
        yield path, value


def _matching(value: Data, query: str, limit: int, fetched_at: datetime) -> tuple[str, str]:
    if isinstance(value, dict) and query.strip() in value:
        return _at_path(value, (query.strip(),), min(limit, _PREVIEW_CHARS))
    if path := exact_path(query):
        return _at_path(value, path, limit)
    q = Question.parse(query, fetched_at, value)
    leaves, arrays = fields(value, ())
    row = _row((), leaves, arrays, q)
    required = {key for key in q.identifiers if not _ISO_DAY.fullmatch(key)}
    if (
        (not q.patterns or row.match.globs)
        and (not required or row.match.exact & required)
        and (focused := _row_text(row, q, limit, None, broad=False))
    ):
        return "Matching fields and records.", focused
    return "No matching fields or records. Data shape:", _preview(value, limit)


def render_data(
    text: str,
    kind: str,
    query: str | None,
    limit: int,
    fetched_at: datetime,
) -> tuple[str, str] | None:
    if query is None and len(text) <= min(limit, _PREVIEW_CHARS):
        return None
    if (parsed := parse(text, kind)) is None:
        return None
    (value,) = parsed
    try:
        if query:
            return _matching(value, query, limit, fetched_at)
        small = kind == "json" and len(text) <= _SMALL_JSON_CHARS and few_records(value, _MAX_ROWS)
        if small and len(text) <= limit:
            return None
        sample = sample_rows(value, min(limit, _PREVIEW_CHARS)) if small else ""
        return (
            ("Data sample:", sample)
            if sample
            else ("Data shape:", _preview(value, limit, show_values=small))
        )
    except (ValueError, RecursionError):
        return None


def named_value(source: bytes, query: str, limit: int) -> str | None:
    """Read an exact key or path from the original, validated adapter response."""
    try:
        parsed = parse(source.decode("utf-8-sig"), "json")
    except UnicodeDecodeError:
        return None
    if parsed is None:
        return None
    tree = parsed[0]
    path = (query,) if isinstance(tree, dict) and query in tree else exact_path(query)
    if not path or resolve_path(tree, path) is None:
        return None
    budget = min(limit, _PREVIEW_CHARS)
    try:
        label, body = _at_path(tree, path, budget)
        if label == "Value at requested path.":
            return body
        _, body = _at_path(tree, path, max(0, budget - len(label) - 1))
        return (label + "\n" + body)[:budget]
    except (ValueError, RecursionError):
        return None
