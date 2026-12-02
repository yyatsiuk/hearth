"""Break oversized passages at whitespace or sentence endings outside bracketed expressions."""

import re
from bisect import bisect_right
from collections.abc import Iterator

# English abbreviation spellings: Cambridge Dictionary, dictionary.cambridge.org/dictionary/english/
# (approx., vs., fig., no., Dr., Mr., Mrs., Ms., Prof., etc., et al.). Dotted initials
# cover e.g. and i.e. without a language-specific list of initialisms.
_ABBREVIATION = re.compile(
    r"(?<!\w)(?:(?:[A-Za-z]\.){2,}|(?:approx|vs|fig|no|dr|mr|mrs|ms|prof|etc|et al)\.)\Z",
    re.I,
)
_CJK_END = "。\uff01\uff1f"
_BREAK = re.compile(r"[()\[\]{}。\uff01\uff1f]|\s+")
_CLOSE = {"(": ")", "[": "]", "{": "}"}


def prose_breaks(text: str) -> Iterator[tuple[int, int, bool]]:
    closing: list[str] = []
    for token in _BREAK.finditer(text):
        mark = token[0]
        if mark in _CLOSE:
            closing.append(_CLOSE[mark])
        elif closing and mark == closing[-1]:
            closing.pop()
        elif not closing and mark in _CJK_END and token.end() < len(text):
            # Han and Kana sentences often meet at punctuation with no whitespace.
            if not text[token.end()].isspace():
                yield token.end(), token.end(), True
        elif not closing and mark.isspace() and token.start() and token.end() < len(text):
            at = token.start()
            if text[at - 1] == "." and _ABBREVIATION.search(text[max(0, at - 24) : at]):
                continue
            yield at, token.end(), text[at - 1] in ".!?" + _CJK_END


def prose_parts(text: str, limit: int, before_example: bool = False) -> Iterator[tuple[int, str]]:
    """Prefer sentence ends; indivisible links, comparisons and tokens may exceed the limit."""
    if len(text) <= limit and not before_example:
        if text:
            yield 0, text
        return
    boundaries = list(prose_breaks(text))
    words = [at for at, _, _ in boundaries]
    sentences = [(end, at) for at, end, sentence in boundaries if sentence]
    # Reserve the last sentence introducing an example, even when the paragraph fits.
    tail = sentences[-1] if before_example and sentences else None
    stop = tail[1] if tail else len(text)
    start = 0
    while stop - start > limit:
        room = start + limit
        i = bisect_right(sentences, (room, room))
        if i and sentences[i - 1][1] > start:
            end = sentences[i - 1][1]
        else:
            j = bisect_right(words, room)
            if j and words[j - 1] > start:
                end = words[j - 1]
            else:
                end = words[j] if j < len(words) else stop
        yield start, text[start:end]
        start = end
        while start < stop and text[start].isspace():
            start += 1
    if start < stop:
        yield start, text[start:stop]
    if tail:
        yield tail[0], text[tail[0] :]
