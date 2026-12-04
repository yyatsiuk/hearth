"""Markdown sections and fields that can state the current document's own dates."""

import re
from collections.abc import Iterator, Sequence
from datetime import datetime

from hearth.text.dates import parse_calendar, plausible
from hearth.text.markdown_cells import cells

_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also|(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?"
    r"|replies|reply (?:from|by|to) .+)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>.+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))",
    re.I,
)
# A byline or a download control stays with the article; neither starts a related story.
_BYLINE_OR_CONTROL = re.compile(r"^\[Download\b|\]\([^)]*/(?:authors?|profiles?)/", re.I)
_TOP = re.compile(r"\[(?:back to )?top\]\(.+\)", re.I)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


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


def _prose_lines(lines: Sequence[str]) -> Iterator[tuple[int, str]]:
    """Fences, indented code and block quotes contain examples or someone else's words."""
    fence = ""
    for index, raw in enumerate(lines):
        marker = _FENCE.fullmatch(raw.rstrip())
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif not raw.startswith(("    ", "\t")) and not raw.lstrip().startswith(">"):
            yield index, raw


def article_lines(lines: Sequence[str]) -> Iterator[tuple[int, str, bool]]:
    """Report whether prose belongs to the article; a linked card may still veto a date."""
    hidden = 0
    card = False
    for index, raw in _prose_lines(lines):
        line = raw.rstrip()
        if boundary := _BOUNDARY.fullmatch(line):
            title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
            level = len(boundary["marks"] or "") or 7
            footer = re.fullmatch(_ABOUT, title, re.I)
            if boundary["link"] and _TOP.fullmatch(line):
                if card:
                    hidden, card = 0, False
                continue
            if boundary["link"] and _BYLINE_OR_CONTROL.search(line):
                continue
            if hidden and level > hidden and not footer:
                continue
            if re.fullmatch(_RELATED, title, re.I):
                hidden, card = level, False
            elif boundary["link"] or re.fullmatch(_LINK, title):
                if not hidden or card:
                    hidden, card = level, True
            else:
                hidden, card = 0, False
        if not hidden or card:
            # A linked edition may contradict a page field, but cannot establish one.
            yield index, raw, not hidden


def article_date_text(markdown: str) -> str:
    """A sidebar or linked story may have a different publication or revision date."""
    return "".join(raw for _, raw, own in article_lines(markdown.splitlines(keepends=True)) if own)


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
