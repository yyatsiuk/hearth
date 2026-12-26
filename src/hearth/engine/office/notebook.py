"""A Jupyter notebook as Markdown: its cells in order, outputs short, pictures named.

The raw JSON is what the file is, and most of it is output metadata and base64 pictures. The
cache keeps that JSON; the view is made for each call, so `mode=full` and a `$.` data query
still read the JSON itself.
"""

from __future__ import annotations

import json
import re
from typing import Any

from hearth.engine.document.assemble import stats
from hearth.engine.extract.markdown import fence
from hearth.models import Document, Mode

# An output is evidence of what a cell did, not the page: a training log runs to thousands of lines.
OUTPUT_LINES = 10
OUTPUT_CHARS = 800
# Colour codes of a traceback, and a picture pasted into a Markdown cell as its bytes.
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DATA_IMAGE = re.compile(r"(!\[[^\]]*\])\(data:[^)]*\)|<img[^>]+src=[\"']data:[^>]*>", re.I)


def _text(value: object) -> str:
    """nbformat writes a text as one string or as its lines."""
    if isinstance(value, list):
        return "".join(part for part in value if isinstance(part, str))
    return value if isinstance(value, str) else ""


def _short(text: str) -> str:
    lines = _ANSI.sub("", text).rstrip().split("\n")
    kept = "\n".join(lines[:OUTPUT_LINES])[:OUTPUT_CHARS]
    if len(lines) > OUTPUT_LINES:
        return f"{kept}\n({len(lines) - OUTPUT_LINES} more lines not shown)"
    return kept if len(kept) == len("\n".join(lines)) else f"{kept}\n(cut here)"


def _output(output: dict[str, Any]) -> str:
    kind = output.get("output_type")
    if kind == "stream":
        return f"Output:\n\n{fence(_short(_text(output.get('text'))))}"
    if kind in {"error", "pyerr"}:
        return f"Error output: {_short(f'{output.get("ename")}: {output.get("evalue")}')}"
    # nbformat 4 keys the values by media type; nbformat 3 by short names beside `output_type`.
    data = output.get("data") if isinstance(output.get("data"), dict) else output
    assert isinstance(data, dict)
    pictures = [key for key in data if key.startswith("image/") or key in {"png", "jpeg", "svg"}]
    parts = [f"[output picture: {key}]" for key in pictures]
    if text := _text(data.get("text/plain", data.get("text"))):
        # Beside a picture the text is only the object's name ("<Figure size 640x480>").
        if not pictures:
            parts.append(f"Output:\n\n{fence(_short(text))}")
    elif not parts:
        kinds = ", ".join(sorted(key for key in data if "/" in key))
        parts = [f"[output: {kinds}]"] if kinds else []
    return "\n\n".join(parts)


def _cell(cell: dict[str, Any], language: str) -> str:
    kind = cell.get("cell_type")
    source = _text(cell.get("source", cell.get("input")))
    if kind == "markdown":
        return _DATA_IMAGE.sub("[picture]", source).strip()
    if kind == "heading":  # nbformat 3
        level = cell.get("level")
        return f"{'#' * min(level, 6) if isinstance(level, int) else '#'} {source.strip()}"
    if kind != "code":
        return fence(source) if source.strip() else ""
    outputs = cell.get("outputs")
    shown = (
        [_output(o) for o in outputs if isinstance(o, dict)] if isinstance(outputs, list) else []
    )
    code = fence(source, language) if source.strip() else ""
    return "\n\n".join(part for part in (code, *shown) if part)


def _cells(book: dict[str, Any]) -> list[dict[str, Any]] | None:
    found = book.get("cells")
    if not isinstance(found, list) and isinstance(sheets := book.get("worksheets"), list):
        found = [c for s in sheets if isinstance(s, dict) for c in s.get("cells") or []]
    return [c for c in found if isinstance(c, dict)] if isinstance(found, list) else None


def _language(book: dict[str, Any]) -> str:
    meta = book.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    for key, name in (("language_info", "name"), ("kernelspec", "language")):
        if isinstance(part := meta.get(key), dict) and isinstance(part.get(name), str):
            return str(part[name])
    return "python"


def notebook_markdown(text: str) -> str | None:
    """The notebook's cells as Markdown; None for text that is not a notebook."""
    if not text.lstrip("\ufeff \t\r\n").startswith("{") or '"nbformat"' not in text:
        return None
    try:
        book = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(book, dict) or not isinstance(book.get("nbformat"), int):
        return None
    cells = _cells(book)
    if cells is None:
        return None
    language = _language(book)
    lead = (
        f"Jupyter notebook: {len(cells)} cells, {language}. Outputs are shortened and pictures "
        "only named; mode=full gives the file's JSON."
    )
    return "\n\n".join([lead, *(part for c in cells if (part := _cell(c, language)))])


def notebook_view(document: Document, mode: Mode, query: str | None) -> Document:
    """A notebook read as its cells, unless the call asks for the JSON itself."""
    if mode == "full" or not document.ok or document.content_type not in {"json", "text"}:
        return document
    shown = notebook_markdown(document.markdown)
    if shown is None:
        return document
    meta = {k: v for k, v in document.meta.items() if k not in {"delimited", "header", "delimiter"}}
    if query and query.startswith("$"):
        return document.model_copy(update={"content_type": "json", "meta": meta})
    return document.model_copy(
        update={"markdown": shown, "content_type": "text", "stats": stats(shown), "meta": meta}
    )
