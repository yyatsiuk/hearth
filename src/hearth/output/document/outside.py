"""Lines from outside a page's main text that share the words of the question.

They come after the passages of the main text, in room of their own, and say where they stand
(engine/document/outside_text.py keeps the text).
"""

import re

from hearth.answers.passages.ranking import lexical_matcher
from hearth.engine.document.outside_text import META
from hearth.models import Document
from hearth.output.document.opening import WHOLE_CHARS, applies

LABEL = "Outside the main text (byline, side column or footer):"
# On the pages where a line outside held the fact, it was the best or second-best match.
_LINES = 4
_ROOM = 1200
_LONGEST = 800
# A menu or a list of links shares a word or two with most questions about its site.
_LINK_TERMS = 3
_SHORT = 60
# "**Budget** $25 million" or "Height: 9 m": the label is the field's name, the rest its value.
_LABEL = re.compile(r"[-*•\s]*(?:\*\*([^*]{1,40})\*\*:?\s*\S|([^:*\[\]]{1,40}):\s+\S)")
_LINK = re.compile(r"!?\[[^\[\]]*\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")

_COOKIES = re.compile(
    r"\bcookies?\b.{0,200}\b(?:accept|consent|privacy|preferences|experience|reject|settings|"
    r"policy)\b|\b(?:accept|consent|manage|reject|uses?)\b.{0,80}\bcookies?\b",
    re.I,
)


def _links_only(line: str) -> bool:
    return "](" in line and len(re.sub(r"[\W_]+", "", _LINK.sub("", line))) < 3


def all_outside(doc: Document, room: int) -> str:
    """Everything outside the main text of a page that is short with it; else empty.

    An asked value can share no word with the question ("Navy" for a color), and a short page
    is shown whole for that reason (opening.py). What stands beside its main text is part of
    that page, its notices and menus too.
    """
    text = doc.meta.get(META, "")
    fits = len(doc.markdown) + len(text) <= WHOLE_CHARS and len(text) <= room
    return text if fits and applies(doc) else ""


def _label(line: str) -> str:
    found = _LABEL.match(line)
    return (found[1] or found[2]) if found else ""


def answers_outside(shown: list[str], doc: Document, query: str) -> bool:
    """Whether a shown line from outside holds a word of the question the main text lacks."""
    if LABEL not in shown:
        return False
    match = lexical_matcher(query)
    unread = set(match(query).terms) - set(match(doc.markdown).terms)
    beside = "\n".join(shown[shown.index(LABEL) + 1 :])
    return bool(unread & set(match(beside).terms))


def outside_lines(doc: Document, query: str, room: int) -> str:
    """The best lines outside the main text, in page order, within `room`; empty for none."""
    text = doc.meta.get(META, "")
    room = min(room, _ROOM)
    if not text or room <= 0:
        return ""
    match = lexical_matcher(query)
    asked = len(match(query).terms)
    if not asked:
        return ""
    lines = text.split("\n")
    found = []
    # A cookie notice answers only a question about cookies.
    about = "cookie" in query.casefold()
    notices = {n for n, line in enumerate(lines) if not about and _COOKIES.search(line)}
    # A field named for something the main text never speaks of needs no second word.
    unread = set(match(query).terms) - set(match(doc.markdown).terms)
    for number, line in enumerate(lines):
        if number in notices:
            continue
        terms = len(match(line).terms)
        field = bool(unread & set(match(_label(line)).terms))
        needed = min(asked, _LINK_TERMS if _links_only(line) else 2)
        if field or terms >= needed:
            found.append((not field, -terms, number))
    kept: dict[int, str] = {}
    for *_, number in sorted(found)[:_LINES]:
        group = [number]
        # "Phone" and its number, or a heading and its one line, are two lines of one fact.
        follows = number + 1 < len(lines) and lines[number + 1] and number + 1 not in notices
        if len(lines[number]) < _SHORT and follows and not _label(lines[number]):
            group.append(number + 1)
        fresh = {n: lines[n][:_LONGEST] for n in group if n not in kept}
        size = sum(len(line) + 1 for line in fresh.values())
        if size <= room:
            kept |= fresh
            room -= size
    return "\n".join(kept[number] for number in sorted(kept))
