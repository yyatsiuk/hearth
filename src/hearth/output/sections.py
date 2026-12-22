"""Address a Markdown document by its headings: an outline first, then one section at a time.

Agents read files well at an offset; a long page should be no different. The outline costs a
few hundred tokens and tells the agent which part of a 40k-token page answers its question.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace

from hearth.models import Document
from hearth.reply_memo import per_reply
from hearth.text.match_text import compatible
from hearth.text.reference_names import signature_names
from hearth.text.statute import heading_id
from hearth.tools.caller import arg, words

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_CHARS_PER_TOKEN = 4  # The common estimate for English prose with Markdown.
# Where a scan for links has something to decide; it jumps over the rest.
_IN_TEXT = re.compile(r"[\\`\[!]")
_IN_LABEL = re.compile(r"[\\`\[\]]")
_IN_TARGET = re.compile(r"[\\()]")


def _code_span_end(text: str, start: int) -> int:
    """Index right after the backtick code span starting at `start` (or the opening run)."""
    end_ticks = start
    while end_ticks < len(text) and text[end_ticks] == "`":
        end_ticks += 1
    fence = text[start:end_ticks]
    close = text.find(fence, end_ticks)
    return close + len(fence) if close != -1 else end_ticks


@dataclass(frozen=True, slots=True)
class InlineLink:
    """One inline Markdown link or image: its span, label and the text in its parentheses."""

    start: int
    end: int
    label: str
    target: str
    image: bool


def _match_inline_link(text: str, start: int) -> InlineLink | None:
    """If an inline Markdown link/image starts at `start`, describe it."""
    n = len(text)
    image = text[start] == "!"
    label_start = start + 2 if image else start + 1
    j = label_start
    while found := _IN_LABEL.search(text, j):
        j = found.start()
        if text[j] == "\\":
            j += 2
        elif text[j] == "`":
            j = _code_span_end(text, j)
        elif text[j] == "[":
            # An unescaped `[` inside a candidate label means an inner link starts later.
            return None
        else:
            break
    else:
        return None
    if j + 1 >= n or text[j + 1] != "(":
        return None
    k = j + 2
    depth = 1
    while depth and (found := _IN_TARGET.search(text, k)):
        k = found.start()
        if text[k] == "\\":
            k += 2
            continue
        depth += 1 if text[k] == "(" else -1
        k += 1
    if depth:
        return None
    return InlineLink(start, k, text[label_start:j], text[j + 2 : k - 1], image)


def inline_links(text: str) -> Iterator[InlineLink]:
    """Inline links and images in order, never inside a code span or after an escape.

    A naive `\\[([^\\]]*)\\]\\([^)]*\\)` regex starts on an escaped `\\[` before a real link
    (`\\&\\[Self::[Item](url)`) and moves `[` into the middle of the signature.
    """
    if "](" not in text:  # every link holds this pair
        return
    i = 0
    while found := _IN_TEXT.search(text, i):
        i = found.start()
        ch = text[i]
        if ch == "\\":
            i += 2
        elif ch == "`":
            i = _code_span_end(text, i)
        elif (ch == "[" or text.startswith("[", i + 1)) and (
            matched := _match_inline_link(text, i)
        ):
            yield matched
            i = matched.end
        else:
            i += 1


def strip_links(text: str, *, keep_labels: bool = True) -> str:
    """Replace inline Markdown links with their labels without crossing escapes or code spans."""
    return _stripped(text, keep_labels) if "](" in text else text


@per_reply
def _stripped(text: str, keep_labels: bool) -> str:
    out: list[str] = []
    at = 0
    for link in inline_links(text):
        out.append(text[at : link.start])
        if keep_labels:
            out.append(link.label)
        at = link.end
    out.append(text[at:])
    return "".join(out)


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


def heading(line: str) -> tuple[int, str] | None:
    """The heading level and addressable title used by section=."""
    if not (match := _HEADING.match(line)):
        return None
    title = strip_links(match.group(2)).replace("**", "").strip() or match.group(2)
    return len(match.group(1)), title


def encloses(parent_level: int, parent: str, level: int, title: str) -> bool:
    # The BGB has seven logical levels. A subchapter belongs to its chapter even
    # though both must use h5 to leave h6 available for individual provisions.
    return parent_level < level or (
        parent_level == level == 5
        and parent.startswith("Chapter ")
        and title.startswith("Subchapter ")
    )


def fence_after_line(fence: str | None, line: str) -> str | None:
    marker = _FENCE.match(line)
    return _fence_after(fence, marker[1], marker[2]) if marker else fence


@per_reply
def sections(markdown: str) -> tuple[Section, ...]:
    """Headings outside code fences, each spanning its own text and its subsections."""
    found: list[Section] = []
    stack: list[Section] = []
    fence: str | None = None
    offset = 0
    for line in markdown.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        was_fenced = fence is not None
        fence = fence_after_line(fence, stripped)
        if not was_fenced and fence is None and (parsed := heading(stripped)):
            level, title = parsed
            while stack and not encloses(stack[-1].level, stack[-1].title, level, title):
                closed = stack.pop()
                found[closed.number - 1] = replace(closed, end=offset)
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
    return tuple(found)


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


def find(document_sections: tuple[Section, ...], query: str) -> Section | None:
    """A section by number, exact title, breadcrumb path, title prefix or title substring."""
    wanted = query.strip()
    if wanted.isdecimal():
        number = int(wanted)
        return next((s for s in document_sections if s.number == number), None)
    folded = compatible(wanted).casefold().lstrip("#").strip()
    tests: tuple[Callable[[Section], bool], ...] = (
        lambda s: compatible(s.title).casefold() == folded,
        lambda s: compatible(" > ".join(s.path)).casefold() == folded,
        lambda s: folded in signature_names(s.title),
        lambda s: compatible(s.title).casefold().startswith(folded),
        lambda s: folded in compatible(s.title).casefold(),
    )
    for test in tests:
        if match := next((s for s in document_sections if test(s)), None):
            return match
    return None


def section_names(paths: Iterable[tuple[int, tuple[str, ...]]]) -> dict[int, str]:
    """Shortest unambiguous exact selector for each heading, including duplicate breadcrumbs."""
    paths = tuple(paths)
    titles = Counter(compatible(path[-1]).casefold() for _, path in paths)
    crumbs = Counter(compatible(" > ".join(path)).casefold() for _, path in paths)
    names: dict[int, str] = {}
    for number, path in paths:
        title, crumb = path[-1], " > ".join(path)
        if (
            titles[compatible(title).casefold()] == 1
            and not title.isdecimal()
            and not compatible(title).startswith("#")
        ):
            names[number] = title
        elif (
            crumbs[compatible(crumb).casefold()] == 1
            and compatible(crumb).casefold() not in titles
            and not compatible(crumb).startswith("#")
        ):
            names[number] = crumb
        else:
            names[number] = str(number)
    return names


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


def _upper_levels(scope: tuple[Section, ...], *, later_window: bool) -> tuple[Section, ...]:
    """The whole scope when it is short, else its sections down to the deepest level that fits."""
    if len(scope) <= OUTLINE_MAX:
        return scope
    levels = sorted({s.level for s in scope})
    fitting = [lv for lv in levels if sum(s.level <= lv for s in scope) <= OUTLINE_MAX]
    deepest = fitting[-1] if fitting else levels[0]
    upper = tuple(s for s in scope if s.level <= deepest)
    # A code can have thousands of provisions. Fill spare lines with its first
    # titles and provisions so the caller can read or drill down by a printed number.
    if any((ref := heading_id(s.title, top=False)) and ref[0] for s in scope):
        shown = {s.number for s in upper[:OUTLINE_MAX]}
        for s in scope:
            if len(shown) == OUTLINE_MAX:
                break
            shown.add(s.number)
        return tuple(s for s in scope if s.number in shown)
    # A PDF window can start mid-chapter, before the first upper-level heading. These
    # opening entries have no listed parent under which the caller could find them.
    prefix = upper[0].number - scope[0].number
    if later_window and prefix and prefix + len(upper) <= OUTLINE_MAX:
        return scope[:prefix] + upper
    return upper


def render_outline(
    doc: Document, document_sections: tuple[Section, ...], within: str | None = None
) -> str:
    """The page's outline, or the outline of one section's subsections (`within`)."""
    total = max(1, len(doc.markdown) // _CHARS_PER_TOKEN)
    lines = [f"Outline: {len(document_sections)} sections · ≈{_size(total)} tokens in the page."]
    first = doc.meta.get("pdf_first_page", "1") if doc.content_type == "pdf" else "1"
    later = first.isascii() and first.isdecimal() and 0 < len(first) <= 12 and int(first) > 1
    mcp_page = f", first_page={first}" if later else ""
    cli_page = f" --first-page {first}" if later else ""
    scope = document_sections
    if within is not None:
        parent = find(document_sections, within)
        if parent is None:
            raise _missing(document_sections, within)
        scope = tuple(s for s in document_sections if parent.start <= s.start < parent.end)
        lines.append(f"Inside section {parent.number}: " + " > ".join(parent.path))
    if not document_sections:
        lines.append(
            words(
                "The page has no headings. Read it with scrape and offset, "
                "or use scrape with a query to find passages.",
                "The page has no headings. Use hearth scrape URL --offset N "
                "or hearth scrape URL --query WORDS.",
            )
        )
        if later:
            lines.append(f"For this page window, keep {arg('first_page', first)}.")
        return "\n".join(lines)
    read = f'Read one with scrape(url, section="<number or title>"{mcp_page})'
    read = words(read, f"Read one with hearth scrape URL --section N{cli_page}")
    lines += [read + "; sizes include subsections.", ""]
    shown = _upper_levels(scope, later_window=later)
    if later and shown[0].number > scope[0].number:
        lines.append(
            f"Sections {scope[0].number}-{shown[0].number - 1} are deeper headings before "
            "the first listed heading. Read them by number."
        )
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
        drill = f'call outline again with section="<number or title>"{mcp_page}'
        drill = words(drill, f"run hearth outline URL --section N{cli_page}")
        lines += [
            "",
            f"Showing {len(shown)} of {len(scope)} sections. To list a section's "
            f"subsections, {drill}.",
        ]
    return "\n".join(lines)


def locate(markdown: str, query: str) -> tuple[tuple[Section, ...], Section]:
    document_sections = sections(markdown)
    section = find(document_sections, query)
    if section is None:
        raise _missing(document_sections, query)
    return document_sections, section


def section_document(doc: Document, query: str) -> tuple[Document, str]:
    return section_view(doc, *locate(doc.markdown, query))


def section_view(
    doc: Document, document_sections: tuple[Section, ...], section: Section
) -> tuple[Document, str]:
    """The document narrowed to one section, and a line naming where that section sits."""
    where = (
        f"Section {section.number} of {len(document_sections)}: "
        + " > ".join(section.path)
        + f" (≈{_size(section.tokens)} tokens)"
    )
    return doc.model_copy(update={"markdown": doc.markdown[section.start : section.end]}), where
