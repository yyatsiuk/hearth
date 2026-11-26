"""Show field values across a small JSON record set under a tight character budget."""

from hearth.data_tree import Data, address, compact


def few_records(value: Data, max_rows: int) -> bool:
    """Keep large collections on their customary single-sample preview."""
    collections = value.values() if isinstance(value, dict) else (value,)
    return all(not isinstance(items, list) or len(items) <= max_rows for items in collections)


def sample_rows(value: Data, limit: int) -> str:
    name = "$"
    if isinstance(value, dict):
        # A tag list is part of a record, not the reply's collection of records.
        arrays = [
            (key, v)
            for key, v in value.items()
            if isinstance(v, list) and v and isinstance(v[0], dict)
        ]
        if len(arrays) != 1:
            return ""
        key, value = arrays[0]
        name = address((key,))
    if not isinstance(value, list) or not value:
        return ""
    count = f" of {len(value)} items (sample)"
    sample = value[:3]
    room = limit - len(f"{name}: {len(sample)}{count}")
    rows = []
    for index, item in enumerate(sample):
        prefix = f"{name}[{index}] "
        budget = room // (len(sample) - index) - len(prefix) - 1
        if (literal := _sample_record(item, budget)) is not None:
            rows.append(prefix + literal)
            room -= len(rows[-1]) + 1
    return "\n".join([f"{name}: {len(rows)}{count}", *rows]) if rows else ""


def _sample_record(item: Data, budget: int) -> str | None:
    literal = compact(item)
    if len(literal) <= budget:
        return literal
    if not isinstance(item, dict):
        return None
    # Keep complete short fields in source order, including fields after a long description.
    tail = " (fields omitted)"
    room = budget - len(tail) - 2
    fields = {key: compact(key) + ":" + compact(value) for key, value in item.items()}
    chosen: set[str] = set()
    for key in sorted(fields, key=lambda k: (item[k] in ("", None), len(fields[k]))):
        needed = len(fields[key]) + bool(chosen)
        if needed <= room:
            chosen.add(key)
            room -= needed
    if not chosen:
        return None
    literal = "{" + ",".join(pair for key, pair in fields.items() if key in chosen) + "}"
    # Name what was left out (a recall's Remedy, say) when the names fit the budget.
    named = f" (fields omitted: {', '.join(key for key in fields if key not in chosen)})"
    return literal + (named if len(literal) + len(named) <= budget else tail)
