"""A numbered feature under the list introduction that names the subject of a question."""

import re
from itertools import groupby

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.answers.passages.literal import QUANTITY_FIELD, text_read
from hearth.search.words import STOP

# Keep the complete subject including its trailing qualifier; a common prefix can
# identify a different model. Unrecognized wording falls back to passage ranking.
_SUBJECT = re.compile(
    r"^(?:listed|given|shown|specified|available) (?:for|in|on) "
    r"| (?:have|contain|hold|need|use)\s*$",
    re.I,
)
_NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_WORDS = re.compile(r"\w+")


def _words(text: str) -> tuple[str, ...]:
    return tuple(w for w in _WORDS.findall(text_read(text).casefold()) if w not in STOP)


def quantity_item(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    if not (m := QUANTITY_FIELD.search(query)):
        return ()
    field = set(_words(m[1]))
    if not field:
        return ()
    # Consecutive subject words include short model qualifiers ('2 W') that the
    # ordinary word scorer discards. The list introduction supplies that context.
    subject = _words(_SUBJECT.sub("", query[m.end() :].strip(" ?.!,'\"")))
    if len(subject) < 2:
        return ()
    candidates = []
    for _, group in groupby(page, key=lambda b: b.path):
        intro = None
        for b in group:
            if not is_list_item(b.text.lstrip()):
                intro = b if b.kind == "prose" and b.text.endswith(":") else None
                continue
            if not intro or not _NUMBER.search(b.text) or not field <= set(_words(b.text)):
                continue
            words = _words(intro.text)
            if any(words[i : i + len(subject)] == subject for i in range(len(words))):
                candidates.append((intro, b))
    return candidates[0] if len(candidates) == 1 else ()
