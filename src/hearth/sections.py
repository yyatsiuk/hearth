"""Address a Markdown document by its headings: an outline first, then one section at a time.

Agents read files well at an offset; a long page should be no different. The outline costs a
few hundred tokens and tells the agent which part of a 40k-token page answers its question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from hearth.models import Document

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
# Docs sites often make each heading a link to itself; the outline needs only its words.
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_CHARS_PER_TOKEN = 4  # The common estimate for English prose with Markdown.


@dataclass(frozen=True, slots=True)
class Section:
    number: int
    level: int
    title: str
    path: tuple[str, ...]
    start: int  # offset of the heading line
    end: int  # offset where the next heading of the same or a higher level begins

    @property
    def tokens(self) -> int:
        return max(1, (self.end - self.start) // _CHARS_PER_TOKEN)


def sections(markdown: str) -> tuple[Section, ...]:
    """Headings outside code fences, each spanning its own text and its subsections."""
    found: list[Section] = []
    stack: list[Section] = []
    fence: str | None = None
    offset = 0
    for line in markdown.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        if marker := _FENCE.match(stripped):
            fence = _fence_after(fence, marker.group(1), marker.group(2))
        elif fence is None and (match := _HEADING.match(stripped)):
            level = len(match.group(1))
            title = _LINK.sub(r"\1", match.group(2)).replace("**", "").strip() or match.group(2)
            while stack and stack[-1].level >= level:
                stack.pop()
            section = Section(
                number=len(found) + 1,
                level=level,
                title=title,
                path=(*(parent.title for parent in stack), title),
                start=offset,
                end=len(markdown),
            )
            found.append(section)
            stack.append(section)
        offset += len(line)
    return tuple(_closed(found))


def _fence_after(fence: str | None, run: str, rest: str) -> str | None:
    """The open fence after a fence line, by the CommonMark rules.

    A fence closes only on a run of the same character at least as long, with nothing after
    it. A Markdown file shown as source is one four-backtick fence around its own
    three-backtick blocks; treating those as closers turned their comments into sections.
    """
    if fence is None:
        # A backtick fence's info string cannot contain a backtick; that line is inline code.
        return None if run[0] == "`" and "`" in rest else run
    closes = run[0] == fence[0] and len(run) >= len(fence) and not rest.strip()
    return None if closes else fence


def _closed(found: list[Section]) -> list[Section]:
    closed = []
    for index, section in enumerate(found):
        later = (other.start for other in found[index + 1 :] if other.level <= section.level)
        closed.append(replace(section, end=next(later, section.end)))
    return closed


def find(document_sections: tuple[Section, ...], query: str) -> Section | None:
    """A section by number, exact title, breadcrumb path, title prefix or title substring."""
    wanted = query.strip()
    if wanted.isdecimal():
        number = int(wanted)
        return next((s for s in document_sections if s.number == number), None)
    folded = wanted.casefold().lstrip("#").strip()
    tests = (
        lambda s: s.title.casefold() == folded,
        lambda s: " > ".join(s.path).casefold() == folded,
        lambda s: s.title.casefold().startswith(folded),
        lambda s: folded in s.title.casefold(),
    )
    for test in tests:
        if match := next((s for s in document_sections if test(s)), None):
            return match
    return None


def _size(tokens: int) -> str:
    return f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)


# An outline should cost a few hundred tokens; RFC 9110's bookmark tree has 311 entries
# (15,000 characters in full). Past this many, only the upper levels are listed.
OUTLINE_MAX = 80


def _missing(document_sections: tuple[Section, ...], query: str) -> ValueError:
    titles = ", ".join(f"{s.number}: {s.title}" for s in document_sections[:12])
    return ValueError(
        f"No section matches {query!r}. "
        + (f"Sections include {titles}." if titles else "The page has no headings.")
    )


def _upper_levels(scope: tuple[Section, ...]) -> tuple[Section, ...]:
    """The whole scope when it is short, else its sections down to the deepest level that fits."""
    if len(scope) <= OUTLINE_MAX:
        return scope
    levels = sorted({s.level for s in scope})
    fitting = [lv for lv in levels if sum(s.level <= lv for s in scope) <= OUTLINE_MAX]
    deepest = fitting[-1] if fitting else levels[0]
    return tuple(s for s in scope if s.level <= deepest)


def render_outline(
    doc: Document, document_sections: tuple[Section, ...], within: str | None = None
) -> str:
    """The page's outline, or the outline of one section's subsections (`within`)."""
    total = max(1, len(doc.markdown) // _CHARS_PER_TOKEN)
    lines = [f"Outline: {len(document_sections)} sections · ≈{_size(total)} tokens in the page."]
    scope = document_sections
    if within is not None:
        parent = find(document_sections, within)
        if parent is None:
            raise _missing(document_sections, within)
        scope = tuple(s for s in document_sections if parent.start <= s.start < parent.end)
        lines.append(f"Inside section {parent.number}: " + " > ".join(parent.path))
    lines += [
        'Read one with scrape(url, section="<number or title>"); sizes include subsections.',
        "",
    ]
    if not document_sections:
        lines.append("The page has no headings; read it with scrape and offset.")
    shown = _upper_levels(scope)
    listed = {s.number for s in shown}
    hidden: dict[int, int] = {}
    for section in scope:
        if section.number not in listed:
            holder = max(
                (s.number for s in shown if s.start <= section.start < s.end), default=None
            )
            if holder is not None:
                hidden[holder] = hidden.get(holder, 0) + 1
    width = len(str(len(document_sections)))
    for section in shown:
        indent = "  " * (section.level - 1)
        title = section.title if len(section.title) <= 90 else section.title[:87] + "..."
        more = f"  (+{hidden[section.number]} subsections)" if section.number in hidden else ""
        lines.append(
            f"{section.number:>{width}}  {indent}{'#' * section.level} {title}"
            f"  ≈{_size(section.tokens)}{more}"
        )
    if len(shown) < len(scope):
        lines += [
            "",
            f"Showing {len(shown)} of {len(scope)} sections. To list a section's "
            'subsections, call outline again with section="<number or title>".',
        ]
    return "\n".join(lines)


def section_document(doc: Document, query: str) -> tuple[Document, str]:
    """The document narrowed to one section, and a line naming where that section sits."""
    document_sections = sections(doc.markdown)
    section = find(document_sections, query)
    if section is None:
        raise _missing(document_sections, query)
    where = (
        f"Section {section.number} of {len(document_sections)}: "
        + " > ".join(section.path)
        + f" (≈{_size(section.tokens)} tokens)"
    )
    return doc.model_copy(update={"markdown": doc.markdown[section.start : section.end]}), where
