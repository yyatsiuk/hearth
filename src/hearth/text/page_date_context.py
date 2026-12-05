"""Recognize which parts of a rendered page can supply its own date."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import date
from itertools import pairwise
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.text.period_text import DATE, DAY, YEAR

if TYPE_CHECKING:
    from hearth.models import Document
    from hearth.text.period_text import Period

HISTORY_LINK = re.compile(r"\[(?:publication|revision|version) history\]\(([^\s()]+)\)", re.I)
_FIELD = re.compile(
    r"^(?:[-*] )?[*_]*(?:first published|published|updated|last (?:updated|modified|reviewed))"
    r"\b[^\n]*",
    re.I | re.M,
)
_HEADING = re.compile(r"^#{1,6} ([^\n]+)", re.M)


def _single_field_group(opening: str) -> bool:
    # A new card can begin at a plain link, even without another heading or history link.
    kinds: set[str] = set()
    separated = False
    for line in opening.splitlines():
        if match := _FIELD.match(line):
            label = match[0].casefold().lstrip("-*_ ")
            kind = (
                "publication" if label.startswith(("published", "first published")) else "revision"
            )
            if separated or kind in kinds:
                return False
            kinds.add(kind)
        elif kinds and _BARE_LINK.match(line.lstrip("-* ")) and not HISTORY_LINK.fullmatch(line):
            separated = True
    return True


def _names_other_record(section: str, heading: str, fragment: str) -> bool:
    for link in re.finditer(r"^(?:[-*] )?\[([^\]\n]+)\]\(([^\s()]+)\)$", section, re.M):
        label, target = link.groups()
        if HISTORY_LINK.fullmatch(link[0]) or label.casefold() == heading.casefold():
            continue
        record = target.rstrip("/").rsplit("/", 1)[-1].split("#")[-1]
        if fragment.casefold() in (record.casefold(), "-".join(label.casefold().split())):
            return True
    return False


def _history_text(text: str, edge: int, title: str, addresses: tuple[str, str]) -> str:
    """Only one dated record under its own heading can claim a local history link."""
    opening = text[:edge]
    links = list(HISTORY_LINK.finditer(opening))
    if not links or not any(
        HISTORY_LINK.fullmatch(line) or (_FIELD.match(line) and HISTORY_LINK.search(line))
        for line in opening.splitlines()
    ):
        return text
    sections = re.split(r"(?m)(?=^#{1,6} )", opening)
    records = [s for s in sections if HISTORY_LINK.search(s) or _FIELD.search(s)]
    unique = len(links) == len(records) == 1
    for i, section in enumerate(sections):
        heading = _HEADING.match(section)
        named = bool(heading and title.casefold().split(" | ")[0] == heading[1].strip().casefold())
        single = _single_field_group(section)
        if unique and named and heading:
            level = heading[0].index(" ")
            if sum(h[0].index(" ") <= level for h in _HEADING.finditer(opening)) != 1:
                unique = False
        if unique and named and single:
            link = links[0]
            address, _, fragment = link[1].partition("#")
            if (
                fragment
                and address in ("", *addresses)
                and not _names_other_record(section, title, fragment)
            ):
                # A standalone control ends card scope; an inline field retains its link
                # for the bounded publication-field reader.
                sections[i] = re.sub(r"(?m)^" + re.escape(link[0]) + r"$", "History", section)
                continue
        if section in records and (not named or not single):
            sections[i] = _hide_fields(section)
        else:
            sections[i] = _FIELD.sub(
                lambda m: ".".ljust(len(m[0])) if HISTORY_LINK.search(m[0]) else m[0], section
            )
    return "".join(sections) + text[edge:]


_FOOTER_FIELD = re.compile(r"^(?:published|updated|last (?:updated|modified|reviewed))\b", re.I)
_FEEDBACK = re.compile(r"was this(?: (?:page|article|guide|document))? helpful\?", re.I)
_RULE = re.compile(r"(?:-{3,}|\*{3,}|_{3,})")
_ITEM_DAY = re.compile(
    rf"\b(?:{YEAR}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/{YEAR}|{DAY.pattern}\s+{YEAR})\b", re.I
)
_SIDEBAR = re.compile(r"\bsidebar\b", re.I)


def _footer_field(text: str, edge: int) -> tuple[int, str] | None:
    """A closing field after the final list needs a separate page-level boundary."""
    start = max(0, len(text) - edge)
    tail = list(_NONEMPTY.finditer(text, start))[-16:]
    # Closing prose can follow a field, but a subsequent list or section means the
    # candidate did not follow the page's last list.
    while tail and not _FOOTER_FIELD.match(tail[-1][0]):
        line = tail.pop()[0].strip()
        if (
            _ITEM.match(line)
            or _BARE_LINK.match(line)
            or _HEADING.match(line)
            or _RULE.fullmatch(line)
        ):
            return None
    if len(tail) < 2:
        return None
    before = tail[-2]
    # A short licensing notice sometimes separates the feedback prompt from its date.
    license_note = bool(re.search(r"\b(?:is|are) licensed\b", before[0], re.I))
    if len(tail) > 2 and license_note and not _ITEM.match(before[0]):
        before = tail[-3]
    if not (_RULE.fullmatch(before[0]) or _FEEDBACK.fullmatch(before[0])):
        return None
    headings = _enclosing(text, before.start())
    for heading in headings:
        if _SIDEBAR.search(heading[1]):
            return heading.start(), ""
    start = headings[-1].end() if headings else 0
    if (first := _dated_list(text[start : before.start()], license_note)) is not None:
        return start + first, ""
    return tail[-1].start(), tail[-1][0]


_NONEMPTY = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_ITEM = re.compile(r"^(?:[-*+] |\d+[.)] )")
_BARE_LINK = re.compile(r"^\[[^\]\n]+\]\([^\n)]+\)")


def _dated_list(section: str, license_note: bool) -> int | None:
    """Inspect the last list back to its start, including dates on continuation lines."""
    count = 0
    bulleted = dated = False
    offset = len(section)
    first = offset
    for raw in reversed(section.splitlines(keepends=True)):
        offset -= len(raw)
        line = raw.strip()
        if not line or (not count and _RULE.fullmatch(line)):
            continue
        listed = bool(_ITEM.match(line))
        item = listed or bool(_BARE_LINK.match(line))
        visible = re.sub(r"\]\([^\n)]*\)", "]", line)
        has_date = bool(_FIELD.match(visible) or _ITEM_DAY.search(visible))
        if not item and not has_date and not raw.startswith((" ", "\t")):
            break
        dated |= has_date
        if item:
            first = offset
            count += 1
        bulleted |= listed
    # A lone card before the page's feedback and licensing notices isn't a list.
    return first if dated and count and (bulleted or count > 1 or not license_note) else None


def _enclosing(text: str, end: int) -> list[re.Match[str]]:
    parents: list[re.Match[str]] = []
    for heading in _HEADING.finditer(text, 0, end):
        level = heading[0].index(" ")
        while parents and parents[-1][0].index(" ") >= level:
            parents.pop()
        parents.append(heading)
    return parents


def _hide_fields(text: str) -> str:
    # Keep edge budgets and line boundaries stable while removing a card's date labels.
    return _FIELD.sub(lambda m: ".".ljust(len(m[0])), text)


def date_context(
    text: str, edge: int, title: str, addresses: tuple[str, str]
) -> tuple[str, tuple[int, str] | None]:
    text = _history_text(text, edge, title, addresses)
    footer = _footer_field(text, edge)
    if footer and not footer[1]:
        start = footer[0]
        return text[:start] + _hide_fields(text[start:]), None
    return text, footer


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def prose_lines(markdown: str) -> Iterator[re.Match[str]]:
    """Page prose outside code samples and quotations, with offsets into the original text."""
    fence = ""
    for m in _NONEMPTY.finditer(markdown):
        raw = m[0].rstrip()
        mark = _FENCE.fullmatch(raw)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            continue
        if mark:
            fence = mark[1]
            continue
        if raw.startswith(("    ", "\t")) or raw.lstrip().startswith(">"):
            continue
        yield m


def starts_dated_entries(lines: list[str]) -> bool:
    """A day introducing a linked item is not a byline when the next items repeat that layout."""
    return (
        len(lines) >= 4
        and bool(_BARE_LINK.match(lines[1]))
        and any(
            (_ITEM_DAY.fullmatch(day) or DAY.fullmatch(day) or _recent_update(day))
            and _BARE_LINK.match(link)
            for day, link in pairwise(lines[2:])
        )
    )


_SECTION = re.compile(r"^ {0,3}#{1,6} (.+)$")
_DESTINATION = re.compile(r"(?:[-*+] |\d+[.)] )?\[([^\]\n]+)\]\(([^#)\s][^)\s]*)\)")


def navigation_sections(markdown: str) -> bool:
    """Different sections sending readers to different destinations identify a landing page."""
    section = 0
    lead = False
    first: tuple[int, str] | None = None
    for match in prose_lines(markdown):
        raw = match[0].rstrip()
        heading = _SECTION.fullmatch(raw)
        if heading:
            section += 1
            lead = True
        link = _DESTINATION.fullmatch(heading[1] if heading else raw)
        # A reference after article prose is not a menu. Landing pages also put an
        # action after the description of each product or installation option.
        if section and link and (lead or link[1].casefold() in {"get started", "learn more"}):
            if first and first[0] != section and first[1] != link[2]:
                return True
            if first is None:
                first = section, link[2]
        if not heading:
            lead = False
    return False


def article_heading(heading: str, doc: Document) -> bool:
    title = (doc.title or "").casefold()
    return bool(
        re.fullmatch(re.escape(heading.casefold()) + r"(?:\s+[|\u2014\u2013-]\s+.+)?", title)
    )


def byline_author(author: str, doc: Document) -> bool:
    return bool(
        re.match(r"by\s+\S", author, re.I)
        or re.search(r"\b(?:team|staff|editors?)$", author, re.I)
        or author == doc.meta.get("author")
    )


_CLOCK_UPDATE = re.compile(
    r"(?:last )?updated:?\s+(?:[01]?\d|2[0-3]):[0-5]\d(?:\s+(?:GMT|UTC|[ECMP][DS]T))?", re.I
)
_AGO = re.compile(r"(?:(?:last )?updated:?\s+)?(\d{1,4}) (minute|hour)s? ago", re.I)


def _article_credit(line: str, doc: Document) -> bool:
    # An opening author credit can stand in for the title. A section, example or
    # sentence ending in "team" cannot establish ownership of the following clock.
    author = doc.meta.get("author")
    name = line[3:] if line[:3].lower() == "by " else ""
    if author and author in (line, name):
        return True
    words = name.split()
    return bool(words) and all(word[0].isupper() for word in words)


def _recent_update(line: str) -> bool:
    if _CLOCK_UPDATE.fullmatch(line):
        return True
    ago = _AGO.fullmatch(line)
    return bool(ago and int(ago[1]) <= (24 if ago[2].lower() == "hour" else 1440))


def byline_matches_day(
    doc: Document, day: str, edge: int, calendar: Callable[[str], Period | None], *, update: bool
) -> bool:
    # Only a complete dateline under this article's heading or author can back its clock.
    opening = doc.markdown[:edge]
    if len(opening) < len(doc.markdown) and doc.markdown[len(opening)] != "\n":
        opening = opening.rpartition("\n")[0]
    lines = [line for line in opening.splitlines() if line.strip()]
    if not lines:
        return False
    if lines[0].startswith("# ") and article_heading(lines[0][2:], doc):
        lines = lines[1:]
    elif not update or not _article_credit(lines[0].partition(" · ")[0], doc):
        return False
    if not lines:
        return False
    if len(lines) > 1 and " · " not in lines[0] and _article_credit(lines[0], doc):
        lines = lines[1:]
    raw, separator, author = lines[0].partition(" · ")
    if separator and _article_credit(raw, doc):
        raw, author = author, raw
    if raw.startswith(("    ", "\t")) or (separator and not byline_author(author, doc)):
        return False
    return not starts_dated_entries(lines) and (
        (update and _recent_update(raw)) or _nearby_day(raw, date.fromisoformat(day), calendar)
    )


def _nearby_day(raw: str, stamp: date, calendar: Callable[[str], Period | None]) -> bool:
    period = calendar(raw)
    if period:
        return period.first == period.last and abs((period.first - stamp).days) <= 1
    # A month and day without a year can cross New Year at UTC midnight.
    if DAY.fullmatch(raw):
        return any(
            (p := calendar(f"{raw} {year}")) and abs((p.first - stamp).days) <= 1
            for year in (stamp.year - 1, stamp.year, stamp.year + 1)
        )
    return False


_VERSION = re.compile(r"(?<![\w.])\d+(?:\.\d+){1,3}(?![\w.])")
_RELEASE_FIELD = re.compile(rf"Release date:\s*({DATE.pattern}|\d{{4}}-\d{{2}}-\d{{2}})", re.I)


def _named_release(slug: str, version: str, heading: str, title: str) -> bool:
    if heading.casefold() not in title.casefold() and "release notes" not in title.casefold():
        return False
    if slug.removeprefix("v") == version:
        return True
    compact = re.fullmatch(r"([a-z][a-z0-9-]*)-(\d+)", slug)
    return bool(
        compact
        and compact[2] == version.replace(".", "")
        and f"{compact[1]} {version}" in heading.casefold()
    )


def release_dateline(url: str, title: str, markdown: str, limit: int) -> str:
    try:
        path = urlsplit(url).path.rstrip("/").split("/")
    except ValueError:
        return ""
    if len(path) < 2 or path[-2].lower() not in {"release", "releases"}:
        return ""
    opening = markdown[:limit]
    if len(markdown) > limit and markdown[limit] != "\n":
        opening = opening.rpartition("\n")[0]
    slug = path[-1].lower()
    credit = False
    version = ""
    for m in prose_lines(opening):
        line = m[0].strip()
        if heading := re.fullmatch(r"#{1,2} ([^\[\]]+)", line):
            text = heading[1]
            if version and (
                dated := re.fullmatch(r"(\d{4}-\d{2}-\d{2}), Version (\S+)(?: .*)?", text, re.I)
            ):
                return dated[1] if dated[2].rstrip(",") == version else ""
            if version:
                break
            match = _VERSION.search(text)
            if match is None:
                continue
            version = match[0]
            if not _named_release(slug, version, text, title):
                break
        elif version:
            if not credit and (field := _RELEASE_FIELD.fullmatch(line.replace("**", ""))):
                return field[1]
            # A release may credit its author or link to its successor before the date.
            if line.startswith("Note:") and version in line and "superseded by" in line:
                continue
            if re.fullmatch(r"[\w .,'\u2019()-]{1,80}", line):
                credit = True
                continue
            break
    return ""


# A linked archive entry, widget or example can carry the same revision as the page.
_AUXILIARY = re.compile(
    r"\b(?:sidebars?|widgets?|banners?|footers?|examples?|archive entr(?:y|ies))\b", re.I
)
_FIELD_BREAKS = ".!?,;:|·-\u2014\u2013"
_INLINE_MARKUP = re.compile(r"(`+).*?\1|\[[^\]\n]*\]\([^\n)]*\)")
UPDATE_LABEL = r"(?:(?:page )?last )?(?:updated|modified|revised|reviewed)"
_UPDATE_FIELD = re.compile(rf"\b{UPDATE_LABEL}\b", re.I)


def body_update_fields(markdown: str, other_section: re.Pattern[str]) -> Iterator[str]:
    """Yield explicit revision fields from article prose, outside cards and auxiliary sections."""
    if not _UPDATE_FIELD.search(markdown):
        return
    first_title = re.search(r"^# ", markdown, re.M)
    hidden = 0
    for match in prose_lines(markdown):
        if first_title and match.start() < first_title.start():
            continue
        raw = match[0]
        line = raw.strip()
        if heading := _SECTION.fullmatch(raw):
            level = len(line.partition(" ")[0])
            if hidden and level > hidden:
                continue
            title = heading[1]
            foreign = other_section.fullmatch(title) or _AUXILIARY.search(title)
            hidden = level if foreign or _BARE_LINK.match(title) or _ITEM_DAY.match(title) else 0
            continue
        if hidden:
            continue
        if _RULE.fullmatch(line) or _FEEDBACK.fullmatch(line) or other_section.fullmatch(line):
            hidden = 7
            continue
        if _BARE_LINK.fullmatch(line) and not re.match(r"^\[(?:follow|subscribe)\]", line, re.I):
            hidden = 7
            continue
        if _ITEM.match(line):
            if _ITEM_DAY.search(line) or _BARE_LINK.match(_ITEM.sub("", line)):
                hidden = 7
            continue
        if line.startswith("|") or _AUXILIARY.match(line):
            continue
        prose = _INLINE_MARKUP.sub(" ", line).replace("**", "")
        for label in _UPDATE_FIELD.finditer(prose):
            prefix = prose[: label.start()].rstrip()
            # A field starts a clause, or is a capitalized metadata label after prose.
            # "The package was updated on ..." dates the package.
            owner = prefix.rstrip(_FIELD_BREAKS + " ").rsplit(" ", 1)[-1]
            if _AUXILIARY.fullmatch(owner):
                continue
            field = not prefix or prefix[-1] in _FIELD_BREAKS
            if field or (
                prefix[-1].isalnum()
                and label[0][0].isupper()
                and prose[label.end() :].startswith(":")
            ):
                yield prose[label.start() :]
