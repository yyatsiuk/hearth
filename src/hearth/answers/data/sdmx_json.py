"""SDMX-JSON data messages as one labelled row per observation.

An SDMX-JSON message keeps each value apart from its labels: the observation is a number
under a key such as "0:2:0", and each position indexes a dimension's list of values in the
structure. The OECD reply for three countries' hours worked printed the structure and
"data.dataSets: 1 object"; the agent joined two JSON paths by hand to get 1338.8, 2228.3
and 1872 (2026-11-30 statistics run). The OECD, the ECB, the BIS, the ILO and UNICEF answer
in this format. Both layouts are read: series keys with observations under them, and flat
observation keys holding every dimension. Versions 1.0 (one `structure`) and 2.x (a list
of `structures` named by each data set) are read the same way.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from hearth.output.table_hints import row_hints
from hearth.reading.continuation import next_read
from hearth.structured.tree import Data, Number
from hearth.tools.caller import arg, command, data_body, scrape_step

_KEY = re.compile(r"\d+(?::\d+)*")
_UNIT = re.compile(r"(?:^|[_\W])unit(?:$|[_\W])", re.I)
MAX_OBSERVATIONS = 200_000


class NotSdmx(ValueError):
    """The document only resembles an SDMX-JSON data message."""


@dataclass(frozen=True, slots=True)
class Component:
    name: str
    labels: tuple[str, ...]  # the label of each listed value; empty when not coded
    time: bool = False
    unit: bool = False

    def value(self, entry: Data) -> str:
        """A coded index's label, or a non-coded value as written."""
        if self.labels and (index := _index(entry)) is not None:
            if index >= len(self.labels):
                raise NotSdmx("Value index out of range")
            return self.labels[index]
        return _text(entry)


@dataclass(frozen=True, slots=True)
class SdmxTable:
    title: str
    constant: tuple[tuple[str, str], ...]  # components with one value in every row
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _text(value: Data) -> str:
    if value is None:
        return ""
    if isinstance(value, Number):
        return value.raw
    if isinstance(value, dict):
        # Localised text: {"en": "Germany"}.
        preferred = value.get("en", next(iter(value.values()), None))
        return _text(preferred) if not isinstance(preferred, dict) else ""
    if isinstance(value, list):
        return ", ".join(_text(item) for item in value)
    return str(value)


def _index(value: Data) -> int | None:
    if isinstance(value, Number) and value.raw.isdecimal():
        return int(value.raw)
    return None


def _label(entry: Data) -> str:
    if not isinstance(entry, dict):
        return _text(entry)
    for key in ("name", "names", "value", "id", "start"):
        if text := _text(entry.get(key)):
            return text
    return ""


def _components(value: Data) -> list[Component]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise NotSdmx("Components are not a list of objects")
    found = []
    for item in value:
        assert isinstance(item, dict)
        values = item.get("values", [])
        if not isinstance(values, list):
            raise NotSdmx("Component values are not a list")
        ident = _text(item.get("id"))
        roles = _text(item.get("roles"))
        name = _label(item) or ident
        found.append(
            Component(
                name,
                tuple(_label(entry) for entry in values),
                ident == "TIME_PERIOD" or "TIME_PERIOD" in roles,
                bool(_UNIT.search(ident) or _UNIT.search(name)),
            )
        )
    return found


def _level(group: Data, *names: str) -> Data:
    if not isinstance(group, dict):
        return None
    return next((group[name] for name in names if name in group), None)


@dataclass(frozen=True, slots=True)
class _Structure:
    title: str
    fixed: list[Component]  # data-set level dimensions: never in a key
    series: list[Component]
    observation: list[Component]
    measures: list[Component]
    set_attributes: list[Component]
    series_attributes: list[Component]
    observation_attributes: list[Component]

    @classmethod
    def read(cls, value: Data) -> "_Structure":
        if not isinstance(value, dict) or not isinstance(value.get("dimensions"), dict):
            raise NotSdmx("No dimensions")
        dimensions, attributes = value["dimensions"], value.get("attributes")
        measures = _components(_level(value.get("measures"), "observation"))
        observation = _components(_level(dimensions, "observation"))
        if not observation:
            raise NotSdmx("No observation dimension")
        return cls(
            _label(value),
            _components(_level(dimensions, "dataSet", "dataset")),
            _components(_level(dimensions, "series")),
            observation,
            measures or [Component("Value", ())],
            _components(_level(attributes, "dataSet", "dataset")),
            _components(_level(attributes, "series")),
            _components(_level(attributes, "observation")),
        )

    def columns(self) -> list[Component]:
        return [
            *self.fixed,
            *self.series,
            *self.observation,
            *self.measures,
            *self.set_attributes,
            *self.series_attributes,
            *self.observation_attributes,
        ]


def _positions(key: str, components: Sequence[Component]) -> list[str]:
    """The labels a key such as "0:2:0" names, one per dimension."""
    if not components and not key:
        return []
    if not _KEY.fullmatch(key):
        raise NotSdmx("Not an SDMX key")
    parts = [int(part) for part in key.split(":")]
    if len(parts) != len(components):
        raise NotSdmx("Key length differs from the dimensions")
    labels = []
    for part, component in zip(parts, components, strict=True):
        if part >= len(component.labels):
            raise NotSdmx("Key position out of range")
        labels.append(component.labels[part])
    return labels


def _values(entries: Data, components: Sequence[Component]) -> list[str]:
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise NotSdmx("Attribute values are not a list")
    return [
        component.value(entries[i] if i < len(entries) else None)
        for i, component in enumerate(components)
    ]


def _groups(data_set: Mapping[str, Data]) -> Iterator[tuple[str, Mapping[str, Data]]]:
    """Each series and its observations; flat observation keys form one series without a key."""
    if isinstance(series := data_set.get("series"), dict):
        for key, group in series.items():
            if not isinstance(group, dict) or not isinstance(group.get("observations"), dict):
                raise NotSdmx("A series without observations")
            yield key, group
    elif isinstance(data_set.get("observations"), dict):
        yield "", {"observations": data_set["observations"]}
    else:
        raise NotSdmx("No series or observations")


def _observations(structure: _Structure, data_set: Mapping[str, Data]) -> Iterator[list[str]]:
    fixed = [component.labels[0] if component.labels else "" for component in structure.fixed]
    set_attributes = _values(data_set.get("attributes"), structure.set_attributes)
    count = len(structure.measures)
    for key, group in _groups(data_set):
        labels = _positions(key, structure.series)
        attributes = _values(group.get("attributes"), structure.series_attributes)
        observations = group["observations"]
        assert isinstance(observations, dict)
        for at, values in observations.items():
            if not isinstance(values, list):
                raise NotSdmx("An observation is not a list")
            yield [
                *fixed,
                *labels,
                *_positions(at, structure.observation),
                *_values(values[:count], structure.measures),
                *set_attributes,
                *attributes,
                *_values(values[count:], structure.observation_attributes),
            ]


def _message(value: Data) -> tuple[list[Data], list[Data]]:
    root = value.get("data") if isinstance(value, dict) else None
    root = root if isinstance(root, dict) and "dataSets" in root else value
    data_sets = root.get("dataSets") if isinstance(root, dict) else None
    if not isinstance(root, dict) or not isinstance(data_sets, list):
        raise NotSdmx("No dataSets")
    structures = root.get("structures")
    if not isinstance(structures, list):
        structures = [root.get("structure")]
    return data_sets, structures


def read(value: Data) -> SdmxTable | None:
    """The message's observations as rows, or None when it is not an SDMX-JSON data message."""
    try:
        data_sets, structures = _message(value)
        read_structures = [_Structure.read(structure) for structure in structures]
        first = read_structures[0]
        rows: list[list[str]] = []
        for data_set in data_sets:
            if not isinstance(data_set, dict):
                raise NotSdmx("A data set is not an object")
            index = _index(data_set.get("structure")) or 0
            if index >= len(read_structures):
                raise NotSdmx("A data set names a missing structure")
            if read_structures[index].columns() != first.columns():
                continue  # several structures in one message: the first one's rows
            rows.extend(_observations(read_structures[index], data_set))
            if len(rows) > MAX_OBSERVATIONS:
                raise NotSdmx("Too many observations to list")
    except (NotSdmx, RecursionError, IndexError):
        return None
    return _table(first, rows) if rows else None


def _table(structure: _Structure, rows: list[list[str]]) -> SdmxTable:
    """Columns that vary, the time period, the value and the unit; the rest said once."""
    columns = structure.columns()
    start = len(structure.fixed) + len(structure.series) + len(structure.observation)
    measures = range(start, start + len(structure.measures))
    kept, constant = [], []
    for i, component in enumerate(columns):
        values = {row[i] for row in rows}
        stated = values != {""}
        if i in measures or (stated and (len(values) > 1 or component.time or component.unit)):
            kept.append(i)
        elif stated:
            constant.append((component.name, next(iter(values))))

    def place(i: int) -> int:
        """Labels first, then the period, the value, the unit and the notes."""
        component = columns[i]
        if component.time:
            return 1
        if i in measures:
            return 2
        if component.unit:
            return 3
        return 0 if i < start else 4

    kept.sort(key=place)
    return SdmxTable(
        structure.title,
        tuple(constant),
        tuple(columns[i].name for i in kept),
        tuple(tuple(row[i] for i in kept) for row in rows),
    )


def render(table: SdmxTable, query: str | None, limit: int, offset: int) -> tuple[str, str, str]:
    """The label, body and footer of the reply: every row in order, or the rows a query names."""
    lead = _lead(table, limit // 3)
    room = max(0, limit - len(lead) - 1)
    if query:
        from hearth.engine.table.query import Query  # noqa: PLC0415 - SDMX replies only
        from hearth.engine.table.selection import Selection  # noqa: PLC0415

        selection = Selection(Query.parse(query), room)
        selection.scan("", iter([table.header, *table.rows]))
        step = (
            f"Omit {arg('query')} to list every observation; "
            if command() in {"scrape", "batch_scrape"}
            else ""
        )
        footer = step + data_body()
        return (
            "SDMX observations, the rows the query names:",
            _joined(lead, row_hints(selection.result(), record_query=True)),
            footer,
        )
    total = len(table.rows)
    if offset >= total:
        return (
            "SDMX observations:",
            f"{arg('offset', offset)} is past the last row: {total:,} rows.",
            data_body(),
        )
    lines = [f"Rows {offset + 1:,}-{{end}} of {total:,}, one per observation:"]
    lines += _markdown([table.header]).split("\n")
    end = offset
    for row in table.rows[offset:]:
        line = _markdown([table.header, row]).split("\n")[-1]
        if sum(len(item) + 1 for item in lines) + len(line) > room:
            break
        lines.append(line)
        end += 1
    lines[0] = lines[0].format(end=f"{end:,}")
    next_page = (
        arg("offset", end)
        if command() == "scrape"
        else scrape_step(f"offset={end}", f"--offset {end}")
    )
    step = f"Next rows: {next_page}; " if end < total else ""
    footer = step + f"{arg('query')} selects rows by their labels and periods; " + data_body()
    if end == offset and end < total:
        footer = f"Increase {arg('max_chars')} to show the next row. " + data_body()
    elif end < total and (concrete := next_read(offset=end)):
        footer = f"{arg('query')} selects rows by their labels and periods; " + data_body()
        footer += "\nNext rows: " + concrete
    return "SDMX observations, one row each:", _joined(lead, "\n".join(lines)), footer


def _markdown(rows: list[tuple[str, ...]]) -> str:
    from hearth.engine.office.reader import table  # noqa: PLC0415 - SDMX replies only

    return table(rows)


def _joined(lead: str, body: str) -> str:
    return f"{lead}\n{body}" if lead else body


def _lead(table: SdmxTable, room: int) -> str:
    """The data set's name and the components with one value in every row."""
    lines = [table.title] if table.title else []
    same = "; ".join(f"{name}: {value}" for name, value in table.constant)
    if same:
        text = f"Same in every row: {same}."
        lines.append(text if len(text) <= room else text[: max(0, room - 1)].rstrip() + "…")
    return "\n".join(lines)
