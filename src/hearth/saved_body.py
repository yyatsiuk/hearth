"""Which saved files hold the source's own body rather than the Markdown reading."""

from pathlib import PurePath

from hearth.models import Document


def writes_body(doc: Document, path: str | PurePath, section: str | None = None) -> bool:
    """A JSON answer saved to a .json path is written as received, so json.load reads it.

    The front matter before it made every such file fail on line 1 (2026-11-26 brief, case 7).
    """
    return (
        doc.content_type == "json" and section is None and PurePath(path).suffix.lower() == ".json"
    )
