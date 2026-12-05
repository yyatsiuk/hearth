"""Bounded schema.org JSON-LD parsing shared by HTML readers."""

import json
import logging
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

log = logging.getLogger(__name__)
# Bound the JSON parse; real JSON-LD blocks are a few kilobytes.
_LD_CAP = 1_000_000
_LD_DEPTH = 8


def schema_types(value: object) -> set[str]:
    values = value if isinstance(value, list) else [value]
    # "Article", "schema:Article" and "https://schema.org/Article" all name one type.
    return {v.rsplit("/", 1)[-1].rsplit(":", 1)[-1] for v in values if isinstance(v, str)}


def ld_items(data: object, depth: int = 0) -> Iterator[Mapping[str, Any]]:
    if depth > _LD_DEPTH:
        return
    if isinstance(data, list):
        for value in data:
            yield from ld_items(value, depth + 1)
    elif isinstance(data, dict):
        yield data
        for key in ("@graph", "mainEntity"):
            if key in data:
                yield from ld_items(data[key], depth + 1)


def ld_documents(texts: Iterable[str]) -> Iterator[object]:
    for script in texts:
        text = script.strip()
        # Some sites still wrap the block for browsers that did not know <script>.
        for opening, closing in (("<!--", "-->"), ("//<![CDATA[", "//]]>"), ("<![CDATA[", "]]>")):
            if text.startswith(opening) and text.endswith(closing):
                text = text[len(opening) : -len(closing)].strip()
        if not text or len(text) > _LD_CAP:
            continue
        try:
            yield json.loads(text, strict=False)  # raw newlines inside strings are common
        except (ValueError, RecursionError) as exc:
            log.debug("Ignoring malformed JSON-LD: %s", type(exc).__name__)
