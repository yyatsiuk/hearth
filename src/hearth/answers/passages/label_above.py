"""A label on a line of its own, and the value under it: "Color:" and then "Navy".

The value shares no word with the question, so no ranking finds it. On 4 of 9 practice pages whose
fact was read and not shown (2026-12-24) it stood like this, once with its label shown alone.
"""

import re
from itertools import pairwise

from hearth.answers.passages.literal import asked_words
from hearth.answers.passages.ranking import lexical_matcher
from hearth.text.match_text import compatible

_LABEL = re.compile(r"^(?:#{1,6} +|[-*] +)?(?:\*\*|__)?([^\W\d_][^:|\n\[\]]{1,48}):(?:\*\*|__)?$")
_LONGEST = 160
# "Example:" above a line of code, or "This:", names no field.
_NO_FIELD = {"example", "note", "output", "page", "result", "return", "that", "this", "usage"}
_PAIRS = 3


def _root(word: str) -> str:
    return word.removesuffix("s") if len(word) > 3 else word


def values_under_labels(markdown: str, query: str, shown: str) -> tuple[str, ...]:
    """Label and value for each label whose words the question all names, unless both are shown."""
    asked = {_root(word) for word in asked_words(compatible(query).casefold())}
    match = lexical_matcher(query)
    lines = [line.strip() for line in markdown.splitlines() if line.strip()]
    delivered = {line.strip() for line in shown.splitlines()}
    found: dict[str, None] = {}
    for label, value in pairwise(lines):
        if not (name := _LABEL.match(label)):
            continue
        words = {_root(word) for word in re.findall(r"[^\W_]+", compatible(name[1]).casefold())}
        if (
            words <= asked
            and words - {_root(word) for word in _NO_FIELD}
            and match(name[1]).terms
            and len(value) <= _LONGEST
            and not value.startswith(("#", "```", "|", "!["))
            and not _LABEL.match(value)
            and not (label in delivered and value in delivered)
        ):
            found[f"{label.lstrip('#-* ')}\n{value}"] = None
        if len(found) == _PAIRS:
            break
    return tuple(found)
