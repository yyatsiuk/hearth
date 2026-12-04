"""Attribute a complete, labelled Markdown field to one document."""

import re
from collections.abc import Iterator
from datetime import datetime

from hearth.text.article_datelines import article_lines
from hearth.text.dates import parse_calendar, plausible
from hearth.text.markdown_cells import cells

# Keep the old opening/closing budgets. The middle can contradict a date, never establish it.
EDGE_CHARS = 1800
EDGE_LINES = 16
# These verbs describe issuing the document itself or revising its contents.
_LABEL = re.compile(
    r"(?:(?P<updated>(?:(?:page )?last )?(?:updated|modified|revised|reviewed)(?: on)?)"
    r"|(?P<release>release date|released(?: on)?|fix published)"
    r"|(?P<date>date)|(?:first )?published(?: on)?|publication date"
    r"|(?P<posting>posted(?: on)?|issued))"
    r"(?:\s*[:·-]\s*|\s+)(?P<value>.+)",
    re.I,
)
# Release days also appear on reviews and product pages. A release notice owns that field.
_RELEASE = re.compile(
    r"\b(?:release notes?|release bulletin|release announcement|security advisory|release v?\d)",
    re.I,
)
# An unqualified Date is a document field on a report/notice, but often a scheduled event elsewhere.
_DOCUMENT = re.compile(
    r"\b(?:report|bulletin|notice|memorandum|memo|advisory|article|letter|newsletter"
    r"|press release)\b",
    re.I,
)
_OWN_SECTION = re.compile(
    r"(?:about this (?:page|article)|(?:document|publication) (?:details|information)|metadata)",
    re.I,
)
_EMAIL = re.compile(r"(?:from|to|subject|sent|message-id|reply-to):", re.I)
_EVENT = re.compile(r"\b(?:event|meetup|webinar|conference|festival|schedule|calendar)\b", re.I)
_VERSION = re.compile(r"(?:(?P<name>[\w. -]+) )?v?\d+(?:\.\d+)+[-\w.]*", re.I)
_MARKUP = re.compile(r"^(?:#{1,6}\s+)?(?:[-+*•]\s+)?")
_EMPHASIS = re.compile(r"(?<!\w)[*_]{1,3}|[*_]{1,3}(?!\w)")


def _field(raw: str) -> re.Match[str] | None:
    if len(raw.strip()) > 150:
        return None  # A label and a calendar value fit on one short line.
    line = _MARKUP.sub("", raw.strip(), count=1)
    if line.startswith("|"):
        # A key and one value identify a field. A column heading dates records below it.
        pair = cells(line)
        if len(pair) != 2:
            return None
        line = _EMPHASIS.sub("", pair[0]).rstrip(":") + ": " + pair[1]
    else:
        # A middle dot separates publisher fields; prose following the date does not.
        line = line.partition(" · ")[0]
    return _LABEL.fullmatch(_EMPHASIS.sub("", line))


def _owned(field: re.Match[str], title: str, section: str) -> bool:
    own_section = not section or bool(_OWN_SECTION.fullmatch(section))
    if field["posting"]:
        return own_section  # A posting under another author or subject can be a reply.
    if field["release"]:
        if own_section:
            return bool(_RELEASE.search(title))
        # A version heading can name this release or an entirely different component.
        version = _VERSION.fullmatch(section)
        if not version or not _RELEASE.search(title):
            return False
        name = version["name"]
        return (
            not name
            or name.lower() in {"release", "version", "edition"}
            or bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", title, re.I))
        )
    if field["date"]:
        return bool(
            own_section
            and not _EVENT.search(title)
            and (_DOCUMENT.search(title) or _RELEASE.search(title))
        )
    return True


def _edge_indices(lines: list[str], indices: range, limit: int) -> Iterator[int]:
    chars = count = 0
    for index in indices:
        raw = lines[index]
        if chars + len(raw.rstrip("\r\n")) > EDGE_CHARS:
            break
        chars += len(raw)
        if raw.strip():
            if count >= limit:
                break
            count += 1
            yield index


def _fields(markdown: str, title: str) -> Iterator[tuple[re.Match[str], bool]]:
    if field := _field(title):
        yield field, _owned(field, title, "")
    edges = markdown[:EDGE_CHARS] + "\n" + markdown[-EDGE_CHARS:]
    if not field and not any(_field(line) for line in edges.splitlines()):
        return  # No edge candidate needs a whole-page check for conflicting dates.
    lines = markdown.splitlines(keepends=True)
    edge = set(_edge_indices(lines, range(len(lines)), EDGE_LINES - 1))
    edge.update(_edge_indices(lines, range(len(lines) - 1, -1, -1), EDGE_LINES))
    section = ""
    heading = ""
    for i, raw, own in article_lines(lines):
        line = raw.strip()
        if line.startswith("# "):
            if not heading:
                heading = line[2:]
            section = "" if heading == line[2:] else line[2:]
        elif re.match(r"^#{2,6} ", line):
            section = line.lstrip("# ")
        if not (field := _field(raw)):
            continue
        if any(_EMAIL.match(lines[j].strip()) for j in (i - 1, i + 1) if 0 <= j < len(lines)):
            continue  # A forwarded message's Date field belongs to the message.
        yield field, own and i in edge and _owned(field, f"{title} {heading}", section)


def labelled_days(title: str, markdown: str, read_at: datetime) -> dict[str, str]:
    """One distinct day per kind; entries for multiple editions establish neither date."""
    seen: dict[str, set[str]] = {}
    eligible: dict[str, str] = {}
    for field, own in _fields(markdown, title):
        value = field["value"]
        if len(value) > 100 or not (when := parse_calendar(value)):
            continue
        kind = "Updated" if field["updated"] else "Published"
        seen.setdefault(kind, set()).add(when.day)
        if own and plausible(when, read_at):
            eligible[kind] = when.day
    return {kind: day for kind, day in eligible.items() if len(seen[kind]) == 1}
