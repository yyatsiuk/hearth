"""Recognise a page that withheld its text because its ad requests were refused.

Measured 2026-11-19 with blocking on: of 80 slow pages and 111 eval pages, four showed a
request to allow ads. Three kept all their text beside it and read faster without their ads
(672 words in 5.1 s against 628 in 15.4 s, 1,032 words in 9.5 s against 978 in 21.0 s, and an
eval article with recall 1.0 in 4.8 s against 19.2 s), so those readings stand. One withheld
its text (36 words left of a 2,576-word page, `thin_content`). Only that kind is a wall, and
the reader reads it again with ads (docs/DESIGN.md section 5, Ad hosts).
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


# A page that showed only the notice may still have hidden text (hidden_text.py).
_SHOWS_LITTLE = frozenset({"thin_content", "hidden_text"})


def ad_block_notice(document: Document) -> str | None:
    """The notice's words when a thin `ok` reading that refused requests asks for its ads.

    A reading with its text beside the notice is the page, read without its ads; only a thin
    one is the notice instead of the page.
    """
    if (
        document.status != "ok"
        or not document.meta.get("blocked_requests")
        or not _SHOWS_LITTLE.intersection(document.diagnostics.warnings)
    ):
        return None
    found = _NOTICE.search(f"{document.title or ''}\n{document.markdown}")
    return " ".join(found.group(0).split()) if found else None
