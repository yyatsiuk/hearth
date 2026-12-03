"""Decide whether a recovery document can stand in for the original wall."""

import re

from hearth.engine.content import content_units
from hearth.models import Document

# wall-105 returned PDF page numbers. Neither a number nor its link target supplies text.
_URL = re.compile(r"https?://[^\s)]+", re.I)


def has_reading(document: Document) -> bool:
    if not document.ok or "thin_content" in document.diagnostics.warnings:
        return False
    text = _URL.sub(" ", document.markdown)
    # Apply the reader's 50-unit floor to letters, preserving its CJK counting convention.
    return content_units("".join(c if c.isalpha() else " " for c in text)) >= 50
