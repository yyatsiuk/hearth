"""Select named fields from the release record, before searching its README prose."""

import json
import re

from hearth.answers.data.output import named_fields, named_value
from hearth.models import Document

# Normalize label punctuation so Requires-Python, requires_python and Requires: Python
# all ask for the field the package publisher declared.
_LABELS = {
    "release_version": r"(?:latest |current )?version",
    "release_python": (
        r"requires python|python requirements?|required python version|python versions? required?"
    ),
    "release_date": r"release date|published(?: date| first file)?|upload (?:time|date)",
    "release_license": r"licen[cs]e(?: expression)?",
    "release_repo": r"repository",
    "release_downloads": r"weekly downloads",
}
_FIELDS = re.compile(r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _LABELS.items()) + r")\b")


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("_", " ")))


def release_field_answer(doc: Document, query: str) -> str:
    if doc.content_type != "adapter" or "release_version" not in doc.meta or "$" in query:
        return ""
    words = _words(query)
    if name := _words(doc.title or ""):
        # "for the-package" and "does the-package require" refer to this record.
        name = re.escape(name)
        words = re.sub(rf"\b(?:for {name}|does {name}(?= require\b))\b", "", words)
        words = " ".join(words.split())
    matches = tuple(_FIELDS.finditer(words))
    # A request mixing README terms with metadata still needs the passage reader.
    if not matches or set(_FIELDS.sub("", words).split()) - {
        "and",
        "the",
        "what",
        "which",
        "is",
        "are",
    }:
        return ""
    keys = dict.fromkeys(m.lastgroup for m in matches)
    if any(key not in doc.meta for key in keys):
        return ""
    return "\n".join(doc.meta[key] for key in keys if key is not None)


def release_values(doc: Document, source: bytes, query: str, limit: int) -> str | None:
    """Read exact metadata keys from the current release's info object."""
    names = re.split(r"(?:\s*,\s*|\s+)", query.strip())
    if not names or not all(name.isidentifier() for name in names):
        return None
    info = json.loads(source).get("info")
    keys = [name for name in names if name != "and"]
    if not isinstance(info, dict) or not keys or not all(key in info for key in keys):
        return None
    # The release list can contain identically named fields for hundreds of older files.
    record = json.dumps({"info": {key: info[key] for key in keys}}).encode()
    if len(keys) == 1:
        return named_value(record, "$.info." + keys[0], limit)
    return named_fields(record, query, limit, doc.fetched_at)
