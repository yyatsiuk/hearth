"""A PUG View record as Markdown: its sections as headings, in the order the page has them.

PUG View describes the page: nested sections, each with values and the reference they come
from. Pictures are left out, and a table the record only names (its rows are loaded by the
page from elsewhere) is said to be on the page. Source: https://pubchem.ncbi.nlm.nih.gov/docs/pug-view
"""

from __future__ import annotations

import base64
import binascii
import csv
from collections.abc import Mapping
from io import StringIO

from hearth.engine.adapters.json_values import items, mapping, records, text
from hearth.text.markdown_table import table

_PICTURES = frozenset({"2D Structure", "3D Conformer"})
_DROPPED = _PICTURES | {"Removed Synonyms"}
# Names that depositors sent in run to thousands, most of them their own catalogue numbers.
_LONG_LISTS = frozenset({"Depositor-Supplied Synonyms"})
_LISTED = 40
_ELSEWHERE = "[Table on the PubChem page; its rows are not in this record.]"
_DEPTH = 8
_Sources = Mapping[str, str]


def sources(references: object) -> dict[str, str]:
    return {
        text(entry.get("ReferenceNumber")): text(entry.get("SourceName"))
        for entry in records(references)
    }


def _source(info: Mapping[str, object], names: _Sources) -> str:
    cited = "; ".join(filter(None, map(text, items(info.get("Reference")))))
    # A short citation says how the value was made; a long one is in the page's reference list.
    if cited and len(cited) <= 120:
        return cited
    return names.get(text(info.get("ReferenceNumber")), "")


def _values(info: Mapping[str, object]) -> list[str]:
    value = mapping(info.get("Value"))
    found = [text(entry.get("String")) for entry in records(value.get("StringWithMarkup"))]
    numbers = ", ".join(filter(None, map(text, items(value.get("Number")))))
    dates = ", ".join(filter(None, map(text, items(value.get("DateISO8601")))))
    found += [numbers, dates]
    unit = text(value.get("Unit"))
    return [f"{entry} {unit}" if unit else entry for entry in found if entry]


def _csv(info: Mapping[str, object]) -> str:
    value = mapping(info.get("Value"))
    if text(value.get("MimeType")) != "text/csv":
        return ""
    encoded = "".join(map(text, items(value.get("Binary"))))
    try:
        decoded = base64.b64decode(encoded).decode("utf-8", "replace")
        return table(list(csv.reader(StringIO(decoded))))
    except (binascii.Error, csv.Error, ValueError):
        return ""


def _entry(info: Mapping[str, object], names: _Sources, limit: int | None, heading: str) -> str:
    if rows := _csv(info):
        return rows
    values = _values(info)
    if not values:
        return ""
    label = text(info.get("Name"))
    label = "" if label.startswith("[") or label == heading else label
    source = _source(info, names)
    cited = f" ({source})" if source else ""
    if len(values) == 1:
        return (f"{label}: " if label else "") + values[0] + cited
    shown = values[:limit]
    lines = [f"- {value}" for value in shown]
    if left := len(values) - len(shown):
        lines.append(f"- [{left} more not listed]")
    head = f"{label}{cited}:" if label else f"From {source}:" if source else ""
    return "\n".join([head, "", *lines] if head else lines)


def _row(name: str, entries: list[dict[str, object]], names: _Sources) -> list[str] | None:
    values = [value for info in entries for value in _values(info)]
    if not name or not values or len(entries) > 4:
        return None
    cited = dict.fromkeys(filter(None, (_source(info, names) for info in entries)))
    return [name, "; ".join(values), "; ".join(cited)]


def _columns(entries: list[dict[str, object]], wanted: list[str]) -> str:
    """Lists named after the columns, as one table when every column is the same length."""
    named = {text(info.get("Name")): _values(info) for info in entries}
    if len(named) != len(entries) or set(named) != set(wanted):
        return ""
    if len({len(values) for values in named.values()}) != 1:
        return ""
    return table([wanted, *zip(*(named[name] for name in wanted), strict=True)])


def _tabled(section: Mapping[str, object], names: _Sources) -> str:
    """The section as the one table the page draws it as; empty when its shape is another."""
    layout = mapping(mapping(section.get("DisplayControls")).get("CreateTable"))
    origin = text(layout.get("FromInformationIn"))
    own, below = records(section.get("Information")), records(section.get("Section"))
    if "ColumnsFromNamedLists" in layout:
        wanted = items(mapping(layout.get("ColumnsFromNamedLists")).get("Name"))
        return "" if below else _columns(own, [text(name) for name in wanted])
    rows: list[list[str] | None] = []
    if origin == "Subsections" and not own and not any(sub.get("Section") for sub in below):
        rows = [
            _row(text(sub.get("TOCHeading")), records(sub.get("Information")), names)
            for sub in below
        ]
    elif origin == "ThisSection" and not below:
        rows = [_row(text(info.get("Name")), [info], names) for info in own]
    complete = [row for row in rows if row is not None]
    if not complete or len(complete) != len(rows):
        return ""
    return table([["Name", "Value", "Reference"], *complete])


def _body(section: Mapping[str, object], names: _Sources, limit: int | None) -> list[str]:
    entries = records(section.get("Information"))
    heading = text(section.get("TOCHeading"))
    blocks = [_entry(info, names, limit, heading) for info in entries]
    if any(text(mapping(info.get("Value")).get("ExternalTableName")) for info in entries):
        blocks.append(_ELSEWHERE)
    return list(dict.fromkeys(filter(None, blocks)))


def section(entry: Mapping[str, object], names: _Sources, depth: int = 2) -> str:
    """One section with its subsections; empty when it holds nothing that can be said."""
    heading = text(entry.get("TOCHeading"))
    if heading in _DROPPED or depth > _DEPTH:
        return ""
    if tabled := _tabled(entry, names):
        blocks = [tabled]
    else:
        blocks = _body(entry, names, _LISTED if heading in _LONG_LISTS else None)
        below = (section(sub, names, depth + 1) for sub in records(entry.get("Section")))
        blocks += filter(None, below)
    if not blocks:
        return ""
    title = [f"{'#' * min(depth, 6)} {heading}"] if heading else []
    return "\n\n".join([*title, *blocks])
