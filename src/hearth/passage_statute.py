"""Select a numbered provision by its printed heading, never a citation in prose."""

import re

from hearth.engine.content import word_count
from hearth.passage_blocks import blocks
from hearth.passage_excerpt import Excerpt, Selection
from hearth.passage_unmatched import page_start
from hearth.sections import Section, sections
from hearth.statute import grouped_sections, heading_id, requested

_SUBSECTION = re.compile(r"^\s*\((?:[0-9]+|[a-z])\)", re.M)
_NAVIGATION = re.compile(r"^[-*] \[Previous\b[^\n]+\n\s*[-*] \[Next\b", re.I | re.M)
_VERSION = re.compile(r"\b(?:versions?|revision history|changes over time)\s*:?$", re.I)


def provision(markdown: str, query: str, limit: int) -> Selection | None:
    wanted = requested(query)
    if wanted is None:
        return None
    matches: list[tuple[tuple[bool, bool, bool], Section]] = []
    provisions = 0
    for section in sections(markdown):
        ref = heading_id(section.title, top=section.level == 1)
        if wanted[0] in {"", "section"} and grouped_sections(section.title, wanted[1]):
            ref = "section", wanted[1]
        if ref is None:
            continue
        unit, number = ref
        if unit and wanted[0] and unit != wanted[0]:
            continue
        # Several headings can repeat an identifier. A numbered operative paragraph
        # immediately below the heading distinguishes it from a contents entry.
        begin = markdown.find("\n", section.start, section.end)
        numbered = begin >= 0 and _SUBSECTION.match(markdown, begin + 1, section.end) is not None
        operative = not _VERSION.search(section.title)
        provisions += operative
        if number == wanted[1]:
            matches.append(((operative, numbered, bool(unit)), section))
    if not matches or (not wanted[0] and provisions != 1):
        return None
    best = max(score for score, _ in matches)
    winners = [s for score, s in matches if score == best]
    if len(winners) != 1:
        return None
    section = winners[0]
    body = markdown[section.start : section.end].rstrip()
    if nav := _NAVIGATION.search(body):
        # Previous/Next inside the text is not the end of the law. Only trim a
        # navigational footer made of links, its linked captions and copyright.
        tail = body[nav.start() :].split("\n\n")
        if all(("](" in p or p.startswith("©")) and not _SUBSECTION.match(p) for p in tail):
            body = body[: nav.start()].rstrip()
    text = body if len(body) <= limit else page_start(body, blocks(body, limit), limit)[0]
    visible = blocks(text, limit)
    result = Excerpt(
        text, True, word_count(text), word_count(markdown), (), clipped=len(text) < len(body)
    )
    return Selection(result, visible)
