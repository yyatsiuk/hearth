"""Read typed documents as bounded trees without loading the browser engine."""

import json
import re
from dataclasses import dataclass
from xml.etree.ElementTree import Element, ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring


@dataclass(frozen=True, slots=True)
class Number:
    raw: str


type Scalar = str | Number | bool | None
type Data = dict[str, Data] | list[Data] | Scalar
type Path = tuple[str | int, ...]

_KEY = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_STEP = re.compile(r"""\.([\w-]+)|\[(0|[1-9]\d{0,8})\]|\[("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\]""")
_TO_DOUBLE_QUOTED = re.compile(r'\\.|"', re.S)
_XML_PAYLOAD = re.compile(r"(?m)^<XML>\s*\n(.*?)\n</XML>\s*$", re.S)
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def compact(value: Data) -> str:
    if isinstance(value, dict):
        return (
            "{" + ",".join(f"{compact(key)}:{compact(item)}" for key, item in value.items()) + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(map(compact, value)) + "]"
    if isinstance(value, Number):
        return value.raw
    return _SURROGATE.sub(lambda m: f"\\u{ord(m[0]):04x}", json.dumps(value, ensure_ascii=False))


def address(path: Path) -> str:
    parts = ["$"]
    for part in path:
        if isinstance(part, str) and _KEY.fullmatch(part):
            parts.append("." + part)
        else:
            parts.append(f"[{part if isinstance(part, int) else compact(part)}]")
    return "".join(parts)


def _double_quoted(key: str) -> str:
    """JSONPath allows a key in single quotes; JSON reads only the double-quoted form."""
    if key.startswith('"'):
        return key
    swap = {"\\'": "'", '"': '\\"'}
    return '"' + _TO_DOUBLE_QUOTED.sub(lambda found: swap.get(found[0], found[0]), key[1:-1]) + '"'


def exact_path(query: str) -> Path | None:
    """Recognize a whole source address, including quoted keys and array indices."""
    text = query.strip().removeprefix("`").removesuffix("`")
    if not text.startswith(("$.", "$[")):
        return None
    parts: list[str | int] = []
    end = 1
    while end < len(text) and (step := _STEP.match(text, end)):
        key, index, quoted = step.groups()
        if key is not None:
            parts.append(key)
        elif index is not None:
            parts.append(int(index))
        else:
            try:
                decoded = json.loads(_double_quoted(quoted))
            except ValueError:
                return None
            assert isinstance(decoded, str)
            parts.append(decoded)
        end = step.end()
    return tuple(parts) if end == len(text) else None


def resolve_path(value: Data, path: Path) -> tuple[Data] | None:
    """Distinguish missing keys from source values that are null."""
    for part in path:
        if isinstance(part, str) and isinstance(value, dict) and part in value:
            value = value[part]
            continue
        if isinstance(part, int) and isinstance(value, list) and part < len(value):
            value = value[part]
            continue
        return None
    return (value,)


def requested_path(value: Data, query: str) -> Path | None:
    """Literal keys win. An unrooted path must resolve; a dotted search term may be prose."""
    text = query.strip()
    if isinstance(value, dict) and text in value:
        return (text,)
    if rooted := exact_path(text):
        return rooted
    text = text.removeprefix("`").removesuffix("`")
    if not text or not isinstance(value, dict):
        return None
    path = exact_path("$." + text)
    return path if path and len(path) > 1 and resolve_path(value, path) is not None else None


def _xml(node: Element, depth: int = 0) -> Data:
    if depth > 48:
        raise ValueError("XML nesting too deep for a preview")
    result: dict[str, Data] = {"@" + name: value for name, value in node.attrib.items()}
    text = (node.text or "").strip()
    if not len(node) and not result:
        return text
    if text:
        result["#text"] = text
    # Prefer short names in feeds. Keep namespace-qualified names for collisions.
    names: dict[str, set[str]] = {}
    for child in node:
        names.setdefault(child.tag.rsplit("}", 1)[-1], set()).add(child.tag)
    elements: dict[str, list[Data]] = {}
    for child in node:
        local = child.tag.rsplit("}", 1)[-1]
        name = local if len(names[local]) == 1 else child.tag
        item = _xml(child, depth + 1)
        if tail := (child.tail or "").strip():
            item = {**(item if isinstance(item, dict) else {"#text": item}), "#tail": tail}
        elements.setdefault(name, []).append(item)
    result.update((name, items if len(items) > 1 else items[0]) for name, items in elements.items())
    return result


def _unique(pairs: list[tuple[str, Data]]) -> dict[str, Data]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return fields


def _invalid(value: str) -> Data:
    raise ValueError(f"Invalid JSON number: {value}")


def parse(text: str, kind: str) -> tuple[Data] | None:
    """None means the source needs raw rendering. A valid JSON null is wrapped."""
    try:
        if kind == "json":
            value: Data = json.loads(
                text.lstrip("\ufeff"),
                parse_int=Number,
                parse_float=Number,
                parse_constant=_invalid,
                object_pairs_hook=_unique,
            )
            return (value,)
        if kind == "text":
            # A plain-text envelope may carry its own well-formed XML member.
            if text.lstrip().startswith("<?xml"):
                text = text.lstrip()
            elif text.count("<XML>") == 1 and (payload := _XML_PAYLOAD.search(text)):
                text = payload[1]
            else:
                return None
        root: Element = fromstring(text, forbid_dtd=True)
        return ({root.tag.rsplit("}", 1)[-1]: _xml(root)},)
    except (ValueError, ParseError, DefusedXmlException, RecursionError):
        return None


@dataclass(frozen=True, slots=True)
class Field:
    path: tuple[str, ...]
    value: Scalar


@dataclass(frozen=True, slots=True)
class Array:
    path: Path
    items: list[Data]


def fields(value: Data, path: Path) -> tuple[list[Field], list[Array]]:
    """Flatten object leaves within one record. An array starts its own record scope."""
    leaves: list[Field] = []
    arrays: list[Array] = []

    def visit(item: Data, relative: tuple[str, ...]) -> None:
        if len(path) + len(relative) > 48:
            raise ValueError("Data nesting too deep for a preview")
        if isinstance(item, dict):
            for key, child in item.items():
                visit(child, (*relative, key))
        elif isinstance(item, list):
            arrays.append(Array((*path, *relative), item))
        else:
            leaves.append(Field(relative, item))

    visit(value, ())
    return leaves, arrays


def project(leaves: list[Field]) -> Data:
    result: dict[str, Data] = {}
    for leaf in leaves:
        if not leaf.path:
            return leaf.value
        parent = result
        for key in leaf.path[:-1]:
            child = parent.setdefault(key, {})
            assert isinstance(child, dict)
            parent = child
        parent[leaf.path[-1]] = leaf.value
    return result
