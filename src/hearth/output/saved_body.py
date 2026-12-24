"""Which saved files hold the source's own body rather than the Markdown reading."""

from pathlib import PurePath
from urllib.parse import urlsplit

from hearth.models import Document
from hearth.output.reply_text import _bounded, _line

# The file extensions that ask for each kind of answer as received.
_BODY_SUFFIXES = {"json": {".json"}, "xml": {".xml", ".atom", ".rss"}}


def html_at_pdf_address(doc: Document) -> bool:
    """A .pdf address can lead to a landing page whose text needs its own attribution."""
    return (
        doc.ok
        and doc.content_type == "html"
        and not doc.meta.get("read_instead")
        and doc.tier != "fallback"
        and urlsplit(doc.url).path.lower().endswith(".pdf")
    )


def writes_body(doc: Document, path: str | PurePath, section: str | None = None) -> bool:
    """A JSON or XML answer saved under its own extension is written as received.

    The front matter before it made every such file fail on line 1: json.load for JSON
    (2026-11-26 brief, case 7), an XML parser for arXiv's Atom answer (research re-run).
    """
    suffixes = _BODY_SUFFIXES.get(doc.content_type, set())
    return section is None and PurePath(path).suffix.lower() in suffixes


def saved_line(doc: Document, saved_path: str, section: str | None) -> str:
    if summary := doc.meta.get("saved_summary"):
        # A data file's rows: how many, of how many sheets, and whether all (table_export).
        size = summary
    elif writes_body(doc, saved_path, section):
        kind = doc.content_type.upper()
        size = f"{len(doc.markdown.encode()):,} bytes, the {kind} body as received"
    else:
        # save_section wrote exactly this text, so its length is the size on disk.
        size = f"{len(doc.markdown):,} characters"
    return _bounded(f"Saved: {_line(saved_path)} ({size})")
