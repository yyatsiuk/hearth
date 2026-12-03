"""Match a numbered heading by its complete section number and title."""

import re

from hearth.answers.passages.blocks import Block, Heading
from hearth.answers.passages.entries import headed_ranges
from hearth.answers.passages.literal import text_read

_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)+(?!\w|\.\d)")
_HEADING = re.compile(r"(\d+(?:\.\d+)+)[.)]?\s*([^\W\d_].*)")


def numbered_heading(page: tuple[Block, ...], query: str) -> Heading | None:
    numbers = set(_NUMBER.findall(query))
    if not numbers:
        return None
    query = text_read(query).casefold()
    matches = []
    for heading, span in headed_ranges(page).items():
        if span == (0, len(page)):
            continue
        named = _HEADING.fullmatch(text_read(heading.title).casefold())
        if not named or named[1] not in numbers:
            continue
        number, title = named.groups()
        # A number also occurs in cross-references, and titles repeat in large
        # manuals. Together they locate a section, including its child headings.
        if re.search(rf"(?<![\w.]){re.escape(number)}[.)]?\s*{re.escape(title)}(?!\w)", query):
            matches.append(heading)
    return matches[0] if len(matches) == 1 else None
