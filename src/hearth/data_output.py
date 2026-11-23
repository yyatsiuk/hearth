"""Project structured records, preserving source paths and array order."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase

from hearth.data_dates import DateRequest, date_field, key_words, request
from hearth.data_tree import (
    Array,
    Data,
    Field,
    Number,
    Path,
    address,
    compact,
    fields,
    parse,
    project,
)
from hearth.search.features import tokens

_QUOTED = re.compile(r'`([^`\n]+)`|"([^"\n]+)"')
_GLOB = re.compile(r"[\w.-]*\*[\w.*?/-]+|[\w.-]+\*")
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

    @classmethod
    def parse(cls, query: str, fetched_at: datetime) -> "Question":
        date = request(query, fetched_at)
        quoted = tuple(a or b for a, b in _QUOTED.findall(date.query))
        globs = tuple(p for p in quoted if "*" in p or "?" in p)
        unquoted = _QUOTED.sub(" ", date.query)
        patterns = tuple(dict.fromkeys((*globs, *_GLOB.findall(unquoted))))[:12]
        plain = date.query
        for pattern in patterns:
            plain = plain.replace(pattern, " ")
        parts = " ".join(key_words(plain))
        words = frozenset(_singular(w) for w in tokens(parts))
        return cls(
            words - _HELPERS, tuple(p for p in quoted if p not in globs)[:12], patterns, date
        )


@dataclass(frozen=True, slots=True)
class Match:
    keys: frozenset[str] = frozenset()
    values: frozenset[str] = frozenset()
    literals: frozenset[str] = frozenset()
    globs: frozenset[str] = frozenset()
    mentions: frozenset[str] = frozenset()

    def __or__(self, other: "Match") -> "Match":
        return Match(
            self.keys | other.keys,
            self.values | other.values,
            self.literals | other.literals,
            self.globs | other.globs,
            self.mentions | other.mentions,
        )

    @property
    def rank(self) -> tuple[int, int, int, int]:
        return len(self.globs), len(self.literals), len(self.values), len(self.keys | self.mentions)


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
        if literal == phrase.casefold()
        or (len(phrase.split()) > 1 and phrase.casefold() in literal)
    )
    if 1 < len(literal) <= 90 and re.search(
        r"(?<![\w./-])" + re.escape(literal) + r"(?![\w./-])", q.date.query.casefold()
    ):
        probes |= frozenset({literal})
    elif field.path and field.path[-1] in _IDENTITY and not re.search(r"[\s:/]", literal):
        # A query for the latest "bookworm" can match a component of a record name.
        probes |= q.words.intersection(re.findall(r"[^\W_]+", literal))
    globs = frozenset(p for p in q.patterns if fnmatchcase(literal, p.casefold()))
    # A long description can supply evidence, but one incidental word in it must not act
    # like a record identifier. Keep that match as field evidence only.
    matches = _words(value) & q.words if "://" not in value else frozenset()
    return Match(
        keys=key & q.words,
        values=matches if len(value) <= 90 else frozenset(),
        literals=probes,
        globs=globs,
        mentions=matches if len(value) > 90 else frozenset(),
    )


@dataclass(frozen=True, slots=True)
class Row:
    path: Path
    leaves: list[Field]
    hits: list[Match]
    children: tuple["Group", ...]
    match: Match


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
    match = _union(iter(hits)) | _union(g.match for g in children)
    return Row(path, leaves, hits, children, match)


def _group(array: Array, q: Question) -> Group:
    paths = [(*array.path, i) for i in range(len(array.items))]
    contents = [fields(value, path) for value, path in zip(array.items, paths, strict=True)]
    dated = date_field([leaves for leaves, _ in contents], q.date)
    name = array.path[-1] if array.path and isinstance(array.path[-1], str) else ""
    label = _words(name)
    scope = label if label <= q.words else frozenset()
    child_query = replace(
        q, words=q.words - scope, date=DateRequest(q.date.query) if dated else q.date
    )
    rows = [
        _row(path, *contents[i], child_query)
        for i, path in enumerate(paths)
        if not dated or ((when := dated[1][i]) is not None and q.date.includes(when))
    ]
    strength = 2 if dated else 3
    rank = max((row.match.rank[:strength] for row in rows), default=(0,) * strength)
    # Use the strongest value selectors in this collection. If the caller named several
    # alternatives, keep ties. Field and container names can select a collection by themselves.
    eligible = [
        row
        for row in rows
        if row.match.rank[:strength] == rank and (scope or dated or any(row.match.rank))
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
    if group.rows and not picked:
        return f"{name}: 0{count}" if group.temporal else ""
    return "\n".join((f"{name}: {len(picked):,}{count}", *(v for _, v in sorted(picked))))


def _row_text(
    row: Row,
    q: Question,
    limit: int,
    date_path: tuple[str, ...] | None,
    *,
    broad: bool,
) -> str:
    direct = _union(iter(row.hits))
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


def _shape(value: Data, path: Path, limit: int) -> Iterator[str]:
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
            yield from _shape(value[0], (*path, 0), limit)
    elif isinstance(value, dict):
        keys = ", ".join(compact(key) for key in list(value)[:20])
        omitted = len(value) - 20
        if omitted > 0:
            keys += f" (+{omitted:,} more)"
        if keys:
            yield f"{name}: keys {keys}"
        if len(path) < 3:
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    yield from _shape(child, (*path, key), limit)
    elif len(line := f"{name} {compact(value)}") <= limit:
        yield line


def _preview(value: Data, limit: int) -> str:
    limit = min(limit, _PREVIEW_CHARS)
    lines = []
    for line in _shape(value, (), limit):
        if len(line) <= limit:
            lines.append(line)
            limit -= len(line) + 1
        if limit <= 0:
            break
    return "\n".join(lines)


def render_data(
    text: str,
    kind: str,
    query: str | None,
    limit: int,
    fetched_at: datetime,
) -> tuple[str, str] | None:
    if query is None and len(text) <= limit and len(text) <= _PREVIEW_CHARS:
        return None
    if (parsed := parse(text, kind)) is None:
        return None
    (value,) = parsed
    try:
        if query:
            q = Question.parse(query, fetched_at)
            leaves, arrays = fields(value, ())
            row = _row((), leaves, arrays, q)
            if (not q.patterns or row.match.globs) and (
                focused := _row_text(row, q, limit, None, broad=False)
            ):
                return ("Matching fields and records.", focused)
            return "No matching fields or records. Data shape:", _preview(value, limit)
        return "Data shape:", _preview(value, limit)
    except (ValueError, RecursionError):
        return None
