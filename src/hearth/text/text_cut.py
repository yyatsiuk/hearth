"""Shorten long text at a sentence end and mark the cut, so a reader knows text follows."""

import re

MARK = " […]"
# A full stop, question or exclamation mark, optionally closed by a quote or bracket,
# followed by white space.
_END = re.compile(r"[.!?][\"')\]]*(?=\s)")


def sentence_cut(text: str, size: int) -> str:
    """The text itself when it fits; otherwise its last whole sentence that fits, marked.

    A first sentence longer than the room ends at a word break instead. Returns an empty
    string when not even the mark fits.
    """
    if len(text) <= size:
        return text
    room = size - len(MARK)
    if room <= 0:
        return ""
    ends = [match.end() for match in _END.finditer(text[: room + 1]) if match.end() <= room]
    # A sentence end that keeps under a third of the room would hide most of what fits.
    if ends and ends[-1] >= room // 3:
        return text[: ends[-1]] + MARK
    head = text[:room]
    words = head.rsplit(None, 1)
    if len(words) == 2 and text[room : room + 1].strip():
        head = words[0]
    return head.rstrip() + MARK
