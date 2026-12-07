"""Select a numbered provision by its printed heading, never a citation in prose."""

import re
from dataclasses import replace

from hearth.answers.passages.article import article_id, before_next_article, printed_article
from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.unmatched import page_start
from hearth.engine.content import word_count
from hearth.output.sections import Section, sections
from hearth.reading.continuation import full_requested
from hearth.text.statute import grouped_sections, heading_id, requested

_SUBSECTION = re.compile(r"^\s*\((?:[0-9]+|[a-z])\)", re.M)
_NAVIGATION = re.compile(r"^[-*] \[Previous\b[^\n]+\n\s*[-*] \[Next\b", re.I | re.M)
_VERSION = re.compile(r"\b(?:versions?|revision history|changes over time)\s*:?$", re.I)


def _leading_regulation(markdown: str, outline: tuple[Section, ...], number: str) -> str:
    # Some regulations print the number on clause (1), below an unnumbered
    # caption. Only bind it to the opening of a document titled as regulations.
    if len(outline) < 2:
        return ""
    title, caption = outline[:2]
    if (
        title.start
        or title.level != 1
        or caption.level <= 1
        or not re.search(r"\bregulations?\b", title.title, re.I)
    ):
        return ""
    opening = markdown[: caption.start].strip()
    if "\n" in opening:
        return ""
    body = markdown[caption.start : caption.end].partition("\n")[2].lstrip()
    if not re.match(rf"{re.escape(number)}\\?\.\s*[\u2013\u2014-]\s*\(1\)", body):
        return ""
    return markdown[: caption.end].rstrip() if re.search(r"^\(2\)", body, re.M) else ""


def provision(markdown: str, query: str, limit: int) -> Selection | None:
    wanted = requested(query) or article_id(query)
    if wanted is None:
        return None
    outline = sections(markdown)
    if (
        wanted[0] == "regulation"
        and not full_requested()
        and (body := _leading_regulation(markdown, outline, wanted[1]))
    ):
        return _selection(body, markdown, limit, 0)
    matches: list[tuple[tuple[bool, bool, bool], Section]] = []
    provisions = 0
    for section in outline:
        ref = heading_id(section.title, top=section.level == 1)
        if wanted[0] == "article" and (ref is None or section.title.startswith("第")):
            ref = article_id(section.title, heading=True)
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
    if (
        not matches
        and wanted[0] == "article"
        and (span := printed_article(markdown, query, wanted[1]))
    ):
        start, end = span
        return _selection(markdown[start:end].rstrip(), markdown, limit, start)
    if not matches or (not wanted[0] and provisions != 1):
        return None
    best = max(score for score, _ in matches)
    winners = [s for score, s in matches if score == best]
    if len(winners) != 1:
        return None
    section = winners[0]
    body = markdown[section.start : section.end].rstrip()
    if wanted[0] == "article":
        body = before_next_article(body)
    if nav := _NAVIGATION.search(body):
        # Previous/Next inside the text is not the end of the law. Only trim a
        # navigational footer made of links, its linked captions and copyright.
        tail = body[nav.start() :].split("\n\n")
        if all(("](" in p or p.startswith("©")) and not _SUBSECTION.match(p) for p in tail):
            body = body[: nav.start()].rstrip()
    return _selection(body, markdown, limit, section.start)


def _selection(body: str, markdown: str, limit: int, start: int) -> Selection:
    text = body if len(body) <= limit else page_start(body, blocks(body, limit), limit)[0]
    visible = tuple(replace(b, start=start + b.start) for b in blocks(text, limit))
    result = Excerpt(
        text, True, word_count(text), word_count(markdown), (), clipped=len(text) < len(body)
    )
    return Selection(result, visible)
