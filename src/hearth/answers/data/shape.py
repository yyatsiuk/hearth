"""The shape of a typed document, and bounded values at one source path."""

from collections.abc import Iterator
from itertools import islice

from hearth.answers.data.tree import (
    Data,
    Field,
    Path,
    address,
    compact,
    fields,
    project,
    resolve_path,
)

MAX_ROWS = 20
MAX_FIELD_CHARS = 900
PREVIEW_CHARS = 2400


def _shape(value: Data, path: Path, limit: int, *, show_values: bool) -> Iterator[str]:
    name = address(path)
    if isinstance(value, list):
        preview = compact(value[0]) if value else ""
        partial = False
        sample_limit = min(limit // 2, MAX_FIELD_CHARS) - len(name) - len("[0] ") - 18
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
        shown = bool(preview and len(line) <= min(limit // 2, MAX_FIELD_CHARS))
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


def preview(value: Data, limit: int, *, show_values: bool = False) -> str:
    limit = min(limit, PREVIEW_CHARS)
    lines = []
    for line in _shape(value, (), limit, show_values=show_values):
        if len(line) <= limit:
            lines.append(line)
            limit -= len(line) + 1
        if limit <= 0:
            break
    return "\n".join(lines)


def at_path(value: Data, path: Path, limit: int) -> tuple[str, str]:
    found = resolve_path(value, path)
    if found is None:
        return "Path not found. Data shape:", preview(value, limit)
    (cell,) = found
    name = address(path)
    line = f"{name} {compact(cell)}"
    if len(line) <= limit:
        return "Value at requested path.", line
    limit = min(limit, PREVIEW_CHARS)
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
        if len(lines) == MAX_ROWS or room < 5:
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
