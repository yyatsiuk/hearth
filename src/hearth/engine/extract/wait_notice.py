"""A page that says, in its own words, that its text is still being prepared.

Some pages draw a notice first and fetch or format their text after it: a law page on
2026-12-19 showed "the text is being formatted, wait a few seconds, or read the page again"
for several seconds with the whole act missing, and a plain wait for quiet text took it for the
finished page (36 words, `thin_content`). Two places use the wording: the settle script keeps
sampling while a short line asks the reader to wait, and a reading that still ends on one says
the page was still loading, so the next step is to read it again and not to look for a login.

The wording is the page's own request to the reader (English, Ukrainian, Russian) and applies
only to a short line of a thin page: an article that tells its readers to wait for a bus is long.
The pattern is written to work as a JavaScript `RegExp` too (no named groups or inline flags).
"""

from __future__ import annotations

import re

# Lines longer than this are prose that mentions waiting, not the page's message to the reader.
NOTICE_MAX_CHARS = 300
# Pages with this many words or more have their text; a notice among it is only a sentence.
THIN_WORDS = 100
# "Please wait", "wait a few seconds", "still loading"; Ukrainian "zachekayte", "pochekayte",
# "zavantazhuyetsya"; Russian "podozhdite", "zagruzhayetsya" (all written in Cyrillic).
WAIT_TEXT = (
    r"please\s+wait|wait\s+(?:a\s+)?(?:few|couple\s+of)\s+seconds|still\s+loading"
    r"|(?:за|по)чекайте|завантажується|завантажиться\s+повністю"
    r"|подождите|загружается|идёт\s+загрузка"
)
_WAIT = re.compile(WAIT_TEXT, re.IGNORECASE)


def asks_to_wait(markdown: str) -> bool:
    """Whether a short line of the page asks the reader to wait for it."""
    return any(
        len(line) <= NOTICE_MAX_CHARS and _WAIT.search(line)
        for line in (raw.strip() for raw in markdown.splitlines())
    )
