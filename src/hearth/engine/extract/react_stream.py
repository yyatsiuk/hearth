"""Read JSON records from a page's serialized React component stream without executing it."""

import json
import re
from collections.abc import Iterator

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node

_PUSH = re.compile(r"\s*self\.__next_f\.push\((\[.*\])\)\s*;?\s*", re.S)
_ROW = re.compile(rb"([0-9a-f]{0,8}):(T([0-9a-f]{1,8}),)?")  # hint rows (":HL") have no id


class LiteralText(str):
    """A length-prefixed string: a leading dollar sign belongs to its content."""


def _chunks(root: Node, *, include_frames: bool) -> Iterator[str]:
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag in {"template", "noscript"} or (node.frame_url and not include_frames):
            continue  # A template is inert, and frames have their own record IDs.
        if node.tag != "script":
            pending.extend(reversed(node.children))
            continue
        script_type = node.attrs.get("type", "").split(";", 1)[0].strip().lower()
        if script_type not in {"", "module", "text/javascript", "application/javascript"}:
            continue
        if node.attrs.get("src") or not (match := _PUSH.fullmatch(text_content(node))):
            continue
        try:
            data = json.loads(match[1])
        except (ValueError, RecursionError):
            continue
        if isinstance(data, list) and len(data) == 2 and data[0] == 1 and isinstance(data[1], str):
            yield data[1]


def records(
    root: Node,
    *,
    limit: int | None = None,
    include_frames: bool = False,
    include_text: bool = False,
) -> Iterator[tuple[str, object]]:
    chunks = bytearray()
    for chunk in _chunks(root, include_frames=include_frames):
        data = chunk.encode(errors="replace")
        if limit is not None and len(chunks) + len(data) > limit:
            return
        chunks.extend(data)
    position = 0
    while match := _ROW.match(chunks, position):
        if match[2]:
            position = match.end() + int(match[3], 16)  # No terminator: the next row follows.
            if include_text:
                if position > len(chunks) or (
                    position < len(chunks) and not _ROW.match(chunks, position)
                ):
                    return
                try:
                    literal = chunks[match.end() : position].decode()
                except UnicodeDecodeError:
                    return  # A declared length split a UTF-8 character.
                yield match[1].decode(), LiteralText(literal)
            continue
        if include_text and chunks.startswith(b"T", match.end()):
            return  # An invalid text length leaves the next record boundary unknown.
        end = chunks.find(b"\n", match.end())
        end = len(chunks) if end < 0 else end
        row = chunks[match.end() : end]
        position = end + 1
        try:
            value = json.loads(row)
        except (ValueError, RecursionError):
            continue
        yield match[1].decode(), value
