"""Shared runs in Japanese, Chinese and Korean questions, measured in visible letters."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cache, lru_cache

from hearth.answers.passages.blocks import Block, Heading, blocks, prefix, without_captions
from hearth.answers.passages.han import chinese_question, fold_han
from hearth.answers.passages.literal import QUOTED, text_read
from hearth.answers.passages.script_opening import (
    POSSESSIVE_SUFFIXES,
    Opening,
    opening_subjects,
    prepare_opening,
    printed_unit,
)
from hearth.engine.content import has_cjk, word_count
from hearth.output.sections import strip_links
from hearth.text.match_text import compatible

_HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f"
_HAN_RUN = re.compile(rf"[{_HAN}]{{2,}}")
_LETTERS = _HAN + "\u3041-\u3096\u30a1-\u30fa\u30fc\u31f0-\u31ff\uac00-\ud7a3"
_RUN = re.compile(rf"[{_LETTERS}]{{2,}}")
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
    plain = QUOTED.sub(" ", query)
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
    if not absent:
        return absent
    fold = chinese_question(query)
    if not (runs := _runs(query)):
        if (
            fold
            and query in absent
            and _RUN.fullmatch(query)
            and _subject_lead(blocks(markdown, 1000), query) is not None
        ):
            return tuple(t for t in absent if t != query)
        return absent
    read = text_read(markdown)
    quoted = {m[0][1:-1] for m in QUOTED.finditer(query)}

    @cache
    def subject_runs() -> frozenset[str]:
        return opening_subjects(blocks(markdown, 1000), query, _RUN)

    missing: list[str] = []
    for word in absent:
        if word in quoted or not any(
            run in word and (_longest(run, read) or (fold and fold_han(run) in subject_runs()))
            for run in runs
        ):
            missing.append(word)
            continue
        # An embedded model, amount or unit is still literal: XQ77 is not 1770.
        for token in _ASCII_TERM.findall(word):
            if not re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", read, re.I | re.A):
                missing.append(token)
    return tuple(dict.fromkeys(missing))


def _shared(run: str, text: str) -> tuple[str, ...]:
    """Maximal common substrings. A contained substring cannot be rarer than its extension."""
    if run in text:
        return (run,)
    terms: list[str] = []
    previous_end = 0
    for start in range(len(run) - 1):
        end = max(start + 2, previous_end + 1)
        if end > len(run) or run[start:end] not in text:
            continue
        while end < len(run) and run[start : end + 1] in text:
            end += 1
        terms.append(run[start:end])
        previous_end = end
    return tuple(terms)


def _page_heading(page: tuple[Block, ...]) -> Heading | None:
    return next((h for b in page for h in b.path if not h.table and not h.caption), None)


def _subject_lead(page: tuple[Block, ...], query: str) -> int | None:
    """A bare subject can introduce its own definition before the first subsection."""
    if not _RUN.fullmatch(query):
        return None
    root = _page_heading(page)
    title = compatible(root.subject_title or root.title) if root else ""
    fold = chinese_question(query)
    if fold:
        title, query = fold_han(title), fold_han(query)
    plain = None
    for i, block in enumerate(page):
        if any(h != root and not h.table and not h.caption for h in block.path):
            break
        if block.kind != "prose":
            continue
        text = fold_han(block.text[: len(query) + 4]) if fold else block.text
        if text.startswith(f"**{query}**"):
            return i
        if plain is None and title == query and text.startswith(query):
            plain = i
    return plain


def split_subject_lead(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    index = _subject_lead(page, query)
    if index is None:
        return page
    block = page[index]
    room = limit - len(prefix(None, block))
    if room <= 0 or len(block.text) <= room:
        return page
    # A long unspaced paragraph may be indivisible at whitespace. Keep its defining
    # sentence eligible at a small budget without changing the source span of either piece.
    # Punctuation followed immediately by Latin text (。NASA) is one source unit.
    # Splitting inside it would mark the unread identifier as already shown.
    end = next(
        (
            m.end()
            for m in re.finditer(r"[。\uff01\uff1f](?=.)", block.text)
            if m.end() <= room and (has_cjk(block.text[m.end()]) or block.text[m.end()].isspace())
        ),
        None,
    )
    if end is None:
        # With no fitting sentence, a break between two printed letters keeps the
        # head of an unspaced definition without splitting a Markdown link or identifier.
        if "](" in block.text or "`" in block.text:
            return page
        end = next(
            (
                i
                for i in range(room, 0, -1)
                if has_cjk(block.text[i - 1]) and has_cjk(block.text[i])
            ),
            None,
        )
        if end is None:
            return page
    words = word_count(block.text[:end])
    first = replace(block, text=block.text[:end], words=words)
    tail = replace(
        block,
        text=block.text[end:],
        words=word_count(block.text[end:]),
        start=block.start + end,
        source_word=block.source_word + words,
        word_start=block.word_start + words,
        joiner="",
    )
    return (*page[:index], first, tail, *page[index + 1 :])


@dataclass(frozen=True, slots=True)
class ScriptMatches:
    groups: tuple[tuple[int, ...], ...] = ()
    common: frozenset[str] = frozenset()
    common_only: bool = False


@dataclass(frozen=True, slots=True)
class _Match:
    index: int
    hits: frozenset[str]
    body: frozenset[str]
    named: tuple[Heading, ...]


def _visible(text: str) -> str:
    return compatible(strip_links(text) if "](" in text else text)


def _section_matches(
    page: tuple[Block, ...], query: str, runs: tuple[str, ...]
) -> tuple[list[_Match], dict[int, set[str]], dict[Heading, set[int]]]:
    @cache
    def terms(text: str) -> frozenset[str]:
        return frozenset(part for run in runs for part in _shared(run, text))

    @cache
    def title(heading: Heading) -> str:
        return _NUMBERING.sub("", _visible(heading.title))

    sections: dict[int, set[str]] = defaultdict(set)
    named_scope: dict[Heading, set[int]] = defaultdict(set)
    matches = []
    for i, block in enumerate(page):
        if not block.text:
            continue
        path = [h for h in block.path if not h.table and not h.caption]
        section = path[-1].number if path else 0
        body = terms(_visible(without_captions(block.text)))
        local = terms(title(path[-1])) if path and path[-1].level > 1 else frozenset()
        named = tuple(
            h for h in path if h.level > 1 and _RUN.search(title(h)) and title(h) in query
        )
        hits = body | local
        sections[section].update(hits)
        for heading in named:
            named_scope[heading].add(section)
        if hits or named:
            matches.append(_Match(i, hits, body, named))
    return matches, sections, named_scope


def script_passages(page: tuple[Block, ...], query: str) -> ScriptMatches:
    """Give shared runs section-frequency weights; a bare subject can name its definition."""
    runs = _runs(query)
    if not runs:
        lead = _subject_lead(page, query)
        return ScriptMatches(((lead,),)) if lead is not None else ScriptMatches()

    matches, sections, named_scope = _section_matches(page, query, runs)
    total = len(sections)

    @cache
    def frequency(term: str) -> int:
        # A shorter form also occurs in every section containing its extension.
        return sum(any(term in hit for hit in hits) for hits in sections.values())

    @cache
    def weight(term: str) -> float:
        count = frequency(term)
        # A possessive suffix does not make the page subject a different search term.
        stem = term[:-1] if term.endswith(POSSESSIVE_SUFFIXES) and len(term) > 2 else term
        if total > 1 and frequency(stem) * 2 > total:
            return 0.0
        return len(term) * math.log1p(total / max(1, count))

    root = _page_heading(page)
    subject = _visible(root.title) if root else ""
    scored = []
    any_rare = False
    for match in matches:
        # A named section owns its text even when its title is widely mentioned in
        # prose. A heading covering most of the outline names the page subject instead.
        name = max(
            (
                len(h.title)
                for h in match.named
                if len(named_scope[h]) * 2 <= total
                and (_visible(h.title) != subject or weight(subject))
            ),
            default=0,
        )
        best = max(map(weight, match.hits), default=0.0)
        any_rare |= best > 0
        if name or best:
            score = (
                name,
                best,
                sum(map(weight, sorted(match.hits))),
                max(map(weight, match.body), default=0.0),
            )
            scored.append((score, match.index))
    scored.sort(key=lambda entry: entry[0], reverse=True)
    return ScriptMatches(
        tuple((i,) for _, i in scored),
        frozenset(r for r in runs if not weight(r)),
        not any_rare and any(m.hits for m in matches),
    )


def question_opening(
    page: tuple[Block, ...], query: str, limit: int
) -> tuple[tuple[Block, ...], Opening]:
    if not (runs := _runs(query)):
        return page, Opening()
    # In 標高は何メートル, the change to kana ends the field. 水深計 is one
    # Han run and must not ask for its shorter prefix 水深.
    fields = frozenset((*runs, *(name for run in runs for name in _HAN_RUN.findall(run))))
    sentence = compatible(query).strip().rstrip("?")
    marker = _QUESTION.search(sentence) if _RUN.fullmatch(sentence) else None
    slot = (
        (sentence[: marker.start()], sentence[marker.end() :])
        if marker and printed_unit(page, sentence[marker.end() :], _visible)
        else None
    )
    return prepare_opening(
        page, query, limit, _RUN, fields, slot, lambda: script_passages(page, query).common_only
    )
