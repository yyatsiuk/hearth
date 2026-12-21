"""One JSON record as labelled cells: leaves by path, lists named or joined, text cut."""

import re
from dataclasses import dataclass
from functools import lru_cache

from hearth.answers.data.json_times import readable
from hearth.structured.dates import key_words
from hearth.structured.tree import Data, Number, Path, address, compact
from hearth.text.text_cut import sentence_cut

TEXT_CUT = 160  # characters of a long string in a record line
LIST_SHOWN = 3  # names or values of a list before "and N more"
_ITEM_CHARS = 80  # one name or value inside a list
_DEPTH = 6
# The field that names a record or a list member, best first (OpenAlex, Crossref, GeoJSON).
NAMING_KEYS = ("display_name", "displayname", "name", "title", "label", "full_name", "fullname")
_PERSON = (("given", "family"), ("first_name", "last_name"), ("firstname", "lastname"))
_FALLBACK_KEYS = ("url", "href", "link", "uri", "doi", "id", "key", "value", "code", "term")
# A field's text sits under these keys: OpenReview's {"value": ...}, an XML element with
# attributes {"@type": ..., "#text": ...}. Names, dates and questions look past them.
WRAPPERS = frozenset({"value", "#text"})


def own_keys(path: tuple[str, ...]) -> list[str]:
    return [key for key in path if key not in WRAPPERS]


_PLAIN_KEY = re.compile(r"[\w-]+")


def dotted(path: Path) -> str:
    """A source path as `$.message.total-results`, the way `exact_path` reads it back."""
    return "$" + "".join(
        f".{key}" if isinstance(key, str) and _PLAIN_KEY.fullmatch(key) else address((key,))[1:]
        for key in path
    )


@dataclass(frozen=True, slots=True)
class Cell:
    path: tuple[str, ...]
    text: str
    empty: bool = False
    items: tuple[str, ...] = ()  # every member of a list, rendered
    total: int = 0
    unit: str = ""  # an epoch time or compact date shown as ISO: "ms", "s" or "day"

    @property
    def label(self) -> str:
        return ".".join(self.path)

    @property
    def depth(self) -> int:
        return len(own_keys(self.path))

    def shown(self, size: int, members: int = LIST_SHOWN) -> str:
        """The value within `size` characters; a list shows `members` before its count."""
        text = joined(self.items, self.total, members) if self.items else self.text
        return cut(text, size)


def asked(cell: Cell, size: int) -> str:
    """A field the question names: text to a sentence end, a list's members as they fit."""
    if not cell.items:
        return sentence_cut(cell.text, size) or cut(cell.text, size)
    members = len(cell.items)
    while members > 1 and len(joined(cell.items, cell.total, members)) > size:
        members -= 1
    return cut(joined(cell.items, cell.total, members), size)


def cut(text: str, size: int) -> str:
    if len(text) <= size:
        return text
    return text[: max(0, size - 1)].rstrip() + "…"


def joined(items: tuple[str, ...], total: int, members: int) -> str:
    head = ", ".join(items[:members])
    return head + (f" and {total - members:,} more" if total > members else "")


def scalar_text(value: Data) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Number):
        return value.raw
    if isinstance(value, str):
        return " ".join(value.split()) or '""'
    return compact(value)


def cells(value: Data, path: tuple[str, ...] = ()) -> tuple[Cell, ...]:
    """Leaves of nested objects by path; a list is one cell. Empty values are marked."""
    if isinstance(value, dict) and value and len(path) < _DEPTH:
        return tuple(cell for key, child in value.items() for cell in cells(child, (*path, key)))
    if isinstance(value, list):
        return (_list_cell(value, path),)
    empty = value is None or value == {} or (isinstance(value, str) and not value.strip())
    if (iso := readable(value, path)) is not None:
        return (Cell(path, iso[0], unit=iso[1]),)
    return (Cell(path, scalar_text(value), empty),)


def _list_cell(values: list[Data], path: tuple[str, ...]) -> Cell:
    if not values:
        return Cell(path, "[]", True)
    named = [name_of(v) if isinstance(v, dict) else None for v in values]
    if all(isinstance(v, dict) for v in values) and not any(named):
        return Cell(path, f"{len(values):,} object{'s' if len(values) != 1 else ''}")
    # A one-member list is usually one value in a list (Crossref's title).
    size = TEXT_CUT if len(values) == 1 else _ITEM_CHARS
    items = tuple(
        cut(name or (scalar_text(v) if not isinstance(v, dict) else compact(v)), size)
        for v, name in zip(values, named, strict=True)
    )
    return Cell(path, joined(items, len(values), LIST_SHOWN), items=items, total=len(values))


def _name_value(value: Data) -> str | None:
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, dict):
        # OpenReview keeps each field's text under `value`.
        value = value.get("value", value.get("#text"))
    if isinstance(value, Number):
        return value.raw
    if isinstance(value, str) and (text := " ".join(value.split())):
        return text
    return None


def name_of(item: dict[str, Data]) -> str | None:
    """A list member's name: a naming field, a person's parts, a nested name, or its link."""
    # An XML link element is named by its address; other attributes (`@term`) count as
    # fields of the same name.
    if text := _name_value(item.get("@href")):
        return text
    lowered = {key.casefold().removeprefix("@"): value for key, value in item.items()}
    for key in NAMING_KEYS:
        if text := _name_value(lowered.get(key)):
            return text
    for first, last in _PERSON:
        parts = [_name_value(lowered.get(key)) for key in (first, last)]
        if any(parts):
            return " ".join(part for part in parts if part)
    for child in item.values():
        if isinstance(child, dict) and (
            text := next((t for k in NAMING_KEYS if (t := _name_value(child.get(k)))), None)
        ):
            return text
    for key, value in item.items():
        words = key_words(key)
        if words and words[-1] in {"name", "title"} and (text := _name_value(value)):
            return text
    return next((t for k in _FALLBACK_KEYS if (t := _name_value(lowered.get(k)))), None)


# What a "<word>_description" may describe and still be the record's own description.
_DESCRIBED = frozenset({"product", "item", "event", "study", "job", "short", "long", "brief"})


def describing(cell: Cell) -> bool:
    """A field that says what the record is about: a description, summary, reason or status.

    openFDA recalls start with city, state and event id; the product and the reason came
    last or not at all (2026-11-26 live check).
    """
    keys = own_keys(cell.path)
    words = key_words(keys[-1]) if keys else ()
    if not words:
        return False
    # The record's own description, not the label of one coded attribute: NYC inspection
    # rows led with "cuisine_description: American" (2026-11-26 review).
    about = words[-1] in {"description", "summary"} and (len(words) == 1 or words[0] in _DESCRIBED)
    return about or words[0] == "reason" or keys[-1].casefold() in {"status", "classification"}


# Fields that say where a record is or which one it is (2026-11-26 civic re-run: Austin's
# permits left the address out "to fit" and kept the status and expiry dates).
_LOCATING = {
    "addr",
    "address",
    "boro",
    "borough",
    "city",
    "location",
    "place",
    "postal",
    "postcode",
    "street",
    "zip",
    "zipcode",
    # Who the record is about when no naming field says it (openFDA's recalling_firm).
    "agency",
    "company",
    "firm",
    "operator",
    "organisation",
    "organization",
    "owner",
}
_RECORD_NUMBER = {"id", "no", "num", "number"}
_UNIT_WORDS = {"currency", "unit", "units", "uom"}
_UNIT_PAIRS = {("currency", "code"), ("currency", "symbol")}
_FIGURE = re.compile(r"[-+]?(?:\d[\d,]*)?\.?\d+(?:[eE][-+]?\d+)?")
# Dates about the record's upkeep rather than the event it records. A plain `updated` stays:
# an Atom entry's updated date is its last revision, which a reader of arXiv asks for.
_UPKEEP = ("status", "expire", "record", "refresh", "load", "process")
_UPKEEP_NAMES = {"cdate", "mdate", "tcdate", "tmdate"}  # OpenReview's creation and edit times


def _key_words(cell: Cell) -> list[str]:
    keys = own_keys(cell.path)
    return [word.rstrip("0123456789") for word in key_words(keys[-1])] if keys else []


def record_number(cell: Cell) -> bool:
    """A record's own number or id, at the top of the record: the field that tells it apart."""
    words = _key_words(cell)
    return len(own_keys(cell.path)) == 1 and bool(words) and words[-1] in _RECORD_NUMBER


def figure(cell: Cell) -> bool:
    """A number the record states (a price, a count), as the cell shows it."""
    return not cell.empty and _FIGURE.fullmatch(cell.text) is not None


def qualifies(unit: Cell, of: Cell) -> bool:
    """Whether `unit` names the currency or unit of the figure `of`, beside it or above it."""
    words = _key_words(unit)
    if not words or not (words[-1] in _UNIT_WORDS or tuple(words[-2:]) in _UNIT_PAIRS):
        return False
    above = own_keys(unit.path)[:-1]
    return own_keys(of.path)[: len(above)] == above


def locating(cell: Cell) -> bool:
    """An address, street, place or city anywhere; a record's own number or id at its top."""
    return any(word in _LOCATING for word in _key_words(cell)) or record_number(cell)


def upkeep(cell: Cell) -> bool:
    """A status, expiry, update or record date: bookkeeping, not the event itself."""
    keys = own_keys(cell.path)
    if not keys:
        return False
    flat = "".join(key_words(keys[-1]))
    timed = flat.endswith(("date", "time", "timestamp", "at", "ed"))
    kept = flat.startswith("last") or any(stem in flat for stem in _UPKEEP)
    return keys[-1].casefold() in _UPKEEP_NAMES or (timed and kept)


@lru_cache(maxsize=1024)
def key_naming_rank(key: str) -> int | None:
    """0 for an exact naming key, 1 for a *_name or *title, None for any other key."""
    if key.casefold() in NAMING_KEYS:
        return 0
    words = key_words(key)
    return 1 if words and words[-1] in {"name", "title"} else None


def naming_rank(cell: Cell) -> tuple[int, int] | None:
    """How well a field names its record: an exact naming key first, then a *_name or *title."""
    keys = own_keys(cell.path)
    if cell.empty or not keys:
        return None
    rank = key_naming_rank(keys[-1])
    return None if rank is None else (rank, len(keys))


def own_names(item: dict[str, Data]) -> list[str]:
    """What a record calls itself: the values of its own naming fields, not nested ones."""
    return [
        text
        for key, child in item.items()
        if key_naming_rank(key) is not None and (text := _name_value(child))
    ]
