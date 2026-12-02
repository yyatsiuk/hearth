"""Shared runs in Japanese, Chinese and Korean questions, measured in visible letters."""

import re
from functools import cache, lru_cache

from hearth.match_text import compatible
from hearth.passage_blocks import Block, Heading, without_captions
from hearth.passage_literal import text_read

_LETTERS = (
    "\u3041-\u3096\u30a1-\u30fa\u30fc\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    "\uf900-\ufaff\U00020000-\U0003134f\uac00-\ud7a3"
)
_RUN = re.compile(rf"[{_LETTERS}]{{2,}}")
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”')
_PARTICLE = re.compile(r"[가-힣]{2,}(?:의|은|는|을|를|에서)(?![가-힣])")
_QUESTION = re.compile(
    r"いくつ|いくら|どこ|どの|なぜ|何|多少|什么|什麼|如何|哪[個个里裡些]|얼마|어떻게"
)
_ASCII_TERM = re.compile(r"[a-zA-Z0-9]+(?:[./_-][a-zA-Z0-9]+)*")
_NUMBERING = re.compile(r"^\d+(?:\.\d+)*[.、]\s*")


@lru_cache(maxsize=128)
def _runs(query: str) -> tuple[str, ...]:
    if query.isascii():
        return ()
    plain = _QUOTED.sub(" ", query)
    runs = tuple(dict.fromkeys(_RUN.findall(plain)))
    if not runs:
        return ()
    # A list of names still asks about each complete name (서울역 첫차 시간표).
    # A sentence, or Korean nouns with attached particles, can share part of a name.
    sentence = (
        "?" in compatible(plain)
        or plain.rstrip().endswith(("ですか", "ますか", "嗎", "吗", "나요", "니까"))
        or _PARTICLE.search(plain)
        or _QUESTION.search(plain)
    )
    return runs if sentence else ()


def _longest(run: str, text: str) -> int:
    if run in text:
        return len(run)
    best = 1
    for start in range(len(run) - 1):
        while start + best < len(run) and run[start : start + best + 1] in text:
            best += 1
    return best if best >= 2 else 0


def missing_script_terms(markdown: str, query: str, absent: tuple[str, ...]) -> tuple[str, ...]:
    """A sentence need not appear verbatim when it shares an unquoted run with the text."""
    if not absent or not (runs := _runs(query)):
        return absent
    read = text_read(markdown)
    quoted = {m[0][1:-1] for m in _QUOTED.finditer(query)}
    missing: list[str] = []
    for word in absent:
        if word in quoted or not any(run in word and _longest(run, read) for run in runs):
            missing.append(word)
            continue
        # An embedded model, amount or unit is still literal: XQ77 is not 1770.
        for token in _ASCII_TERM.findall(word):
            if not re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", read, re.I | re.A):
                missing.append(token)
    return tuple(dict.fromkeys(missing))


def script_passages(page: tuple[Block, ...], query: str) -> tuple[tuple[int, ...], ...]:
    """A named heading owns its text; elsewhere the longest shared run ranks first."""
    runs = _runs(query)
    if not runs:
        return ()

    @cache
    def title_match(heading: Heading) -> tuple[int, tuple[int, ...]]:
        title = _NUMBERING.sub("", compatible(heading.title))
        named = len(title) if _RUN.search(title) and title in query else 0
        return named, tuple(_longest(run, title) for run in runs)

    scores = []
    for i, block in enumerate(page):
        if not block.text:
            continue
        titles = [
            title_match(h) for h in block.path if not h.table and not h.caption and h.level > 1
        ]
        named = max((size for size, _ in titles), default=0)
        text = text_read(without_captions(block.text))
        body = tuple(_longest(run, text) for run in runs)
        local = titles[-1][1] if titles else body
        shared = tuple(map(max, zip(body, local, strict=True)))
        if longest := max(shared):
            scores.append(((-named, -longest, -sum(shared), -max(body)), i))
    return tuple((i,) for _, i in sorted(scores))
