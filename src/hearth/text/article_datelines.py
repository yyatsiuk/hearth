"""Markdown sections and fields that can state the current document's own dates."""

import re
from collections.abc import Iterable, Iterator

from hearth.text.dates import field_day
from hearth.text.markdown_cells import cells

_LINE = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>[^\n]+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))[ \t]*$",
    re.I | re.M,
)


# A reply has its own author and posting date, just like a related story.
_COMMENTS = re.compile(
    r"(?:(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?|replies|reply (?:from|by|to) .+)", re.I
)
_BYLINE_OR_CONTROL = re.compile(r"^\[Download\b|\]\([^)]*/(?:authors?|profiles?)/", re.I)
_TOP = re.compile(r"\[(?:back to )?top\]\(.+\)", re.I)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


# Keep the old opening/closing budgets. The middle can contradict a date, never establish it.
EDGE_CHARS = 1800
EDGE_LINES = 16
# These verbs describe issuing the document itself or revising its contents.
_LABEL = re.compile(
    r"(?:(?P<updated>(?:(?:page )?last )?(?:updated|modified|revised|reviewed)(?: on)?)"
    r"|(?:first )?published(?: on)?|publication date"
    r"|(?P<posting>posted(?: on)?|issued))"
    r"(?:\s*[:·-]\s*|\s+)(?P<value>.+)",
    re.I,
)
_TABLE_LABEL = re.compile(
    r"(?:posted(?: on)?|issued|(?:last (?:updated|modified)|first published)(?: on)?)", re.I
)
_OWN_SECTION = re.compile(
    r"(?:about this (?:page|article)|(?:document|publication) (?:details|information)|metadata)",
    re.I,
)
_MARKUP = re.compile(r"^(?:#{1,6}\s+)?(?:[-+*•]\s+)?")
_EMPHASIS = re.compile(r"(?<!\w)[*_]{1,3}|[*_]{1,3}(?!\w)")


def _sections(
    lines: Iterable[tuple[int, str]], *, fields: bool
) -> Iterator[tuple[int, str, bool, bool]]:
    """Yield position, text, article ownership and whether a posting can belong to this section."""
    hidden = 0
    first_heading = section = fence = ""
    card = False
    for pos, raw in lines:
        line = raw.rstrip("\r\n") if fields else raw
        if fields:
            marker = _FENCE.fullmatch(line.rstrip())
            if fence:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = ""
                continue
            if marker:
                fence = marker[1]
                continue
            if line.startswith(("    ", "\t")) or line.lstrip().startswith(">"):
                continue
            line = line.lstrip(" ")  # Up to three spaces can precede a Markdown heading.
        if boundary := _BOUNDARY.fullmatch(line):
            title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
            level = len(boundary["marks"] or "") or 7
            if fields and boundary["link"] and _BYLINE_OR_CONTROL.search(line):
                continue
            if fields and card and _TOP.fullmatch(line):
                hidden, card = 0, False
                continue
            if not hidden or level <= hidden or re.fullmatch(_ABOUT, title, re.I):
                card = bool(boundary["link"] or re.fullmatch(_LINK, title))
                related = re.fullmatch(_RELATED, title, re.I) or (
                    fields and _COMMENTS.fullmatch(title)
                )
                hidden = level if card or related else 0
                if level == 1 and not first_heading:
                    first_heading = title
                section = "" if level == 1 and title == first_heading else title
        elif fields and _COMMENTS.fullmatch(line.strip()):
            hidden, card = 7, False
        if not fields or not hidden or card:
            yield pos, raw, not hidden, not section or bool(_OWN_SECTION.fullmatch(section))


def article_date_text(markdown: str) -> str:
    """Remove related sections through the next peer heading."""
    boundaries = ((m.start(), m[0]) for m in _BOUNDARY.finditer(markdown))
    kept: list[str] = []
    start: int | None = 0
    for pos, _, own, _ in _sections(boundaries, fields=False):
        if own and start is None:
            start = pos
        elif not own and start is not None:
            kept.append(markdown[start:pos])
            start = None
    if not kept:
        return markdown
    if start is not None:
        kept.append(markdown[start:])
    return "\n".join(kept)


def _field(raw: str, *, candidate: bool = False) -> re.Match[str] | None:
    # List and emphasis marks format the field without changing who published the page.
    line = _MARKUP.sub("", raw.strip(), count=1)
    if line.startswith("|"):
        # A key and one value identify a field. A column heading dates records below it.
        pair = cells(line)
        if len(pair) != 2:
            return None
        key = _EMPHASIS.sub("", pair[0]).rstrip(":")
        if candidate and not _TABLE_LABEL.fullmatch(key):
            return None
        field = _LABEL.fullmatch(key + ": " + _EMPHASIS.sub("", pair[1]))
        return field if field and field.start("value") == len(key) + 2 else None
    return _LABEL.fullmatch(_EMPHASIS.sub("", line))


def labelled_fields(
    title: str, markdown: str, missing: set[str], metadata: bool
) -> Iterator[tuple[str, str, bool]]:
    """An edge field may date the page. A matching field anywhere else may only contradict it."""
    head = list(_LINE.finditer(markdown[:EDGE_CHARS]))[: EDGE_LINES - 1]
    start = max(0, len(markdown) - EDGE_CHARS)
    tail = list(_LINE.finditer(markdown, start))[-EDGE_LINES:]
    edge = {m.start(): f for m in (*head, *tail) if (f := _field(m[0], candidate=True))}
    title_field = _field(title, candidate=True)
    if title_field:
        edge[-1] = title_field
        yield _kind(title_field), title_field["value"], True
    if not metadata and not any(_kind(f) in missing for f in edge.values()):
        return
    lines = ((m.start(), m[0]) for m in _LINE.finditer(markdown))
    for pos, raw, own, posting in _sections(lines, fields=True):
        if field := _field(raw):
            # The date itself must fit at the edge, even if the byline continues beyond it.
            candidate = edge.get(pos)
            eligible = own and candidate and (posting or not field["posting"])
            if eligible and candidate and candidate["value"] != field["value"]:
                eligible = field_day(candidate["value"]) == field_day(field["value"])
            yield _kind(field), field["value"], bool(eligible)


def _kind(field: re.Match[str]) -> str:
    return "Updated" if field["updated"] else "Published"
