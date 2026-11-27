"""Which saved files hold the source's own body rather than the Markdown reading."""

from pathlib import PurePath

from hearth.models import Document

# The file extensions that ask for each kind of answer as received.
_BODY_SUFFIXES = {"json": {".json"}, "xml": {".xml", ".atom", ".rss"}}


def writes_body(doc: Document, path: str | PurePath, section: str | None = None) -> bool:
    """A JSON or XML answer saved under its own extension is written as received.

    The front matter before it made every such file fail on line 1: json.load for JSON
    (2026-11-26 brief, case 7), an XML parser for arXiv's Atom answer (research re-run).
    """
    suffixes = _BODY_SUFFIXES.get(doc.content_type, set())
    return section is None and PurePath(path).suffix.lower() in suffixes
