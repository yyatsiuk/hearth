"""Recognise a page that answered refused ad requests by asking for its ads back.

Measured 2026-11-19 on the 80 pages the ad host list was built from, read with blocking: one
site withheld its text behind "please allow ads" (36 words left of a 2,576-word page) and two
covered theirs with a request to turn the ad blocker off (docs/DESIGN.md section 5, Ad hosts).
Such a reading is a wall, not the page, so the reader reads the page again with ads.
"""

from __future__ import annotations

import re

from hearth.models import Document

# A request to stop blocking ads, in the words such notices use: "you are using an ad
# blocker", "turn off / disable / pause your ad blocker", "ad blockers prevent us from ...",
# "please allow ads". Bounded gaps keep a match inside one sentence.
_NOTICE = re.compile(
    r"\b(?:using|disable|disabling|turn(?:ing)? off|pause|pausing|whitelist|allowlist)\b"
    r"[^.!?\n]{0,40}\bad[ -]?blockers?\b"
    r"|\bad[ -]?blockers?\b[^.!?\n]{0,40}\b(?:detected|prevent|prevents|enabled)\b"
    r"|\b(?:please\s+)?allow(?:ing)?\s+ads\b",
    re.IGNORECASE,
)


def ad_block_notice(document: Document) -> str | None:
    """The notice's words when an `ok` reading that refused requests asks for its ads back."""
    if document.status != "ok" or not document.meta.get("blocked_requests"):
        return None
    found = _NOTICE.search(f"{document.title or ''}\n{document.markdown}")
    return " ".join(found.group(0).split()) if found else None
