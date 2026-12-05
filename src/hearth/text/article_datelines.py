"""Read dates that belong to the article, including labels marked as Markdown."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from itertools import islice
from typing import TYPE_CHECKING
from urllib.parse import urljoin

from hearth.text.dates import EARLIEST_YEAR, month_number, parse_when
from hearth.text.period_text import LabelledPeriods, chronological

if TYPE_CHECKING:
    from hearth.models import Document
    from hearth.text.period_text import Period, StatedPeriod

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


def _section(boundary: re.Match[str], hidden: int, *, replies: bool = False) -> int:
    title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
    level = len(boundary["marks"] or "") or 7
    if hidden and level > hidden and not re.fullmatch(_ABOUT, title, re.I):
        return hidden
    if boundary["link"] or re.fullmatch(_LINK, title) or re.fullmatch(_RELATED, title, re.I):
        return level
    return level if replies and _REPLIES.fullmatch(title) else 0


def article_date_text(markdown: str) -> str:
    """A related section or a linked story's card can supply its own Published line.

    Leave it out through the next peer heading. An explicit 'About this page' footer
    belongs to the current article and can supply its dateline after the cards.
    """
    kept: list[str] = []
    start = hidden = 0
    for boundary in _BOUNDARY.finditer(markdown):
        level = _section(boundary, hidden)
        if level and not hidden:
            kept.append(markdown[start : boundary.start()])
        elif hidden and not level:
            start = boundary.start()
        hidden = level
    if not kept:
        return markdown
    if not hidden:
        kept.append(markdown[start:])
    return "\n".join(kept)


# Only the added Markdown route strips a list marker or emphasis around the label.
_BULLET = re.compile(r"^[-+*•][ \t]+")
_EMPHASIS = re.compile(r"^([*_]{1,3})([^*_]+?)\1")
_LINE = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_REPLIES = re.compile(
    r"(?:(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?|replies|reply (?:from|by|to) .+)", re.I
)


def _unmark(raw: str) -> tuple[str, bool]:
    line = raw.strip(" #\t\r\n")
    value = _EMPHASIS.sub(r"\2", _BULLET.sub("", line))
    return value, value != line


def date_fields(
    title: str, markdown: str, *, standalone_links: bool = True
) -> Iterator[tuple[int, str, bool]]:
    """Examples and quotations cannot date the article; other stories can only contradict it."""
    yield -1, _unmark(title)[0], True
    fence = ""
    hidden = 0
    for m in _LINE.finditer(markdown):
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
        line = raw.lstrip()
        if boundary := _BOUNDARY.fullmatch(line):
            if standalone_links or not boundary["link"]:
                hidden = _section(boundary, hidden, replies=True)
        elif _REPLIES.fullmatch(line):
            hidden = 7
        yield m.start(), _unmark(raw)[0].strip(" *_").replace("**", ""), not hidden


_CREDIT_LINK = r"\[[^\]\n]+\]\([^()\s]+\)"
_BOOK = re.compile(
    rf"^(?:- )?\*{{0,2}}Authors?:\*{{0,2}}[ \t]*\n"
    rf"(?P<credits>(?:\s*[-*] {_CREDIT_LINK},?[ \t]*\n)+)"
    r"\s*\*{0,2}Publisher:\*{0,2}[ \t]*\n(?:[^\n]*\n){1,8}?\s*ISBN:\s*[\d-]{10,}",
    re.M,
)
_PAPER = re.compile(
    rf"^#{{1,2}} (?P<title>[^\n]+)\n\s*(?P<credits>### {_CREDIT_LINK}(?:, {_CREDIT_LINK})+)"
    r"\n\s*Published:",
    re.M,
)
_HISTORY = re.compile(r"\[(?:publication|revision|version) history\]\(([^\s()]+)\)", re.I)
_REVIEW = re.compile(r"^Last updated \d{4}-\d{2}-\d{2} UTC\.$", re.I)
_LICENSE = re.compile(r"\bcontent of this (?:page|article) is licensed\b", re.I)


def _self_link(target: str, doc: Document) -> bool:
    address, _, fragment = target.partition("#")
    return bool(fragment) and address in {"", doc.final_url, doc.url}


def credited_description(doc: Document, summary: str, name: str) -> bool:
    # The publisher explicitly attributes the same lead paragraph to the linked writer.
    description = doc.meta.get("description", "")
    return bool(
        summary
        and re.match(
            re.escape(summary)
            + r"\s+(?:made|written|prepared) by "
            + re.escape(name)
            + r"(?:[.,]|\s+using\b|$)",
            description,
            re.I,
        )
    )


def record_opening(doc: Document, opening: str) -> str:
    def book(match: re.Match[str]) -> str:
        # Catalogue entries carry the same fields. The heading must name this book;
        # a printed edition month can run directly into its title in extracted text.
        headings = re.findall(r"^#{1,6} ([^\n]+)$", opening[: match.start()], re.M)
        title = (doc.title or "").partition(" | ")[0].rstrip(" :").casefold()
        if not headings or not title or not headings[-1].casefold().startswith(title):
            return match[0]
        suffix = headings[-1].casefold()[len(title) :].strip()
        if suffix and not (
            re.fullmatch(r"[a-z]+ \d{4}", suffix) and month_number(suffix.split()[0])
        ):
            return match[0]
        return match[0].replace(match["credits"], "\n")

    def paper(match: re.Match[str]) -> str:
        title = match["title"].casefold()
        if (doc.title or "").casefold().split(" | ")[0] != title:
            return match[0]
        return match[0].replace(match["credits"], "Authors")

    # Remove only author links in bibliographic fields so preceding cards retain their dates.
    opening = _BOOK.sub(book, opening)
    opening = _PAPER.sub(paper, opening)
    return _HISTORY.sub(
        lambda m: (
            "History"
            if _self_link(m[1], doc) and m.start() == opening.rfind("\n", 0, m.start()) + 1
            else m[0]
        ),
        opening,
    )


def _own_download(line: str, doc: Document) -> bool:
    link = re.fullmatch(r"\[Download[^\]]*\]\(([^\s()]+)\)", line, re.I)
    if not link:
        return False
    page = doc.final_url.partition("#")[0].partition("?")[0]
    try:
        target: str = urljoin(doc.final_url, link.group(1))
        return target == page + ".pdf"
    except ValueError:
        return False


def owned_edge_lines(
    doc: Document, edge: int, corroborates: Callable[[str, str, str], bool]
) -> dict[int, str]:
    """Only complete fields in the original opening or closing budget can gain ownership."""
    text = doc.markdown
    lines = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
    head = list(islice(lines.finditer(text, 0, edge), 15))
    found: dict[int, str] = {}
    for index, item in enumerate(head):
        if item.end() < len(text) and text[item.end()] != "\n":
            break
        line = item[0]
        link = _HISTORY.search(line)
        if (
            line.startswith("Published:")
            and link
            and link.end() == len(line)
            and _self_link(link[1], doc)
        ):
            found[item.start()] = line[: link.start()].rstrip()
        # A later date in advisory prose cannot overrule a pair of labelled fields
        # agreeing independently with both publication and modification metadata.
        if (
            index >= 2
            and _own_download(head[index - 2][0], doc)
            and corroborates(line, "Updated", "modified_time")
            and corroborates(head[index - 1][0], "Published", "published_time")
        ):
            found[item.start()] = line
    tail = list(lines.finditer(text, max(0, len(text) - edge)))
    if (
        len(tail) >= 2
        and _REVIEW.fullmatch(tail[-1][0])
        and (_LICENSE.search(tail[-2][0]) or tail[-2][0].casefold() == "was this page helpful?")
    ):
        found[tail[-1].start()] = tail[-1][0]
    return found


_CONTROL_LINK = re.compile(r"^\[([^]\n]+)\]\(([^\s()]+)\)$")
_AUDIO = re.compile(r"Listen to (?:this |the )?article \d{1,3}:\d{2}", re.I)
_CITATION = re.compile(r"^\*\*Suggested citation for this article:\*\* ([^\n]+)$", re.M | re.I)


def _article_control(text: str, heading_end: int, doc: Document) -> re.Match[str] | None:
    """Only a corroborated writer credit or the article player identifies a byline link."""
    lines = list(_LINE.finditer(text, heading_end))
    for index, match in enumerate(lines[:3]):
        line = match[0]
        if link := _CONTROL_LINK.fullmatch(line):
            player = (
                link[1].lower().startswith("download ")
                and index + 1 < len(lines)
                and _AUDIO.fullmatch(lines[index + 1][0])
            )
            credited = index == 1 and credited_description(doc, lines[0][0], link[1])
            return match if credited or player else None
        if line.startswith(("#", "[", "-", ">", "`", "~", "*")):
            break
    return None


def page_date_text(doc: Document, opening_chars: int) -> str:
    opening = record_opening(doc, doc.markdown[:opening_chars])
    markdown = opening + doc.markdown[opening_chars:]
    heading = re.search(r"^# ([^\n]+)$", opening, re.M)
    title = (doc.title or "").casefold()
    if not heading or not re.fullmatch(
        re.escape(heading[1].casefold()) + r"(?:\s+[|\u2014\u2013-]\s+.+)?", title
    ):
        return article_date_text(markdown)
    if control := _article_control(opening, heading.end(), doc):
        markdown = markdown[: control.start()] + " " + markdown[control.end() :]
    # A publisher's suggested citation naming this article starts its own closing material.
    for citation in _CITATION.finditer(markdown, max(0, len(markdown) - opening_chars)):
        if heading[1].casefold() in citation[1].replace("**", "").casefold():
            return (
                article_date_text(markdown[: citation.start()])
                + "\n"
                + article_date_text(markdown[citation.start() :])
            )
    return article_date_text(markdown)


def marked_edges(
    title: str, markdown: str, opening: str, closing_chars: int, *, pdf: bool
) -> Iterator[tuple[int, str, bool]]:
    """Only complete marked lines within the original head and tail budgets can date a page."""
    head = list(_LINE.finditer(opening))
    tail = [] if pdf else list(_LINE.finditer(markdown, max(0, len(markdown) - closing_chars)))
    text, marked = _unmark(title)
    if marked:
        yield -1, text, True
    for opening_edge, lines in ((True, head if pdf else head[:15]), (False, tail[-16:])):
        for match in lines:
            text, marked = _unmark(match[0])
            if marked and (match.end() == len(markdown) or markdown[match.end()] == "\n"):
                yield match.start(), text, opening_edge


@dataclass(frozen=True, slots=True)
class PageDatelines(LabelledPeriods):
    limits: tuple[int, int, re.Pattern[str]]

    def opening(self, doc: Document) -> str:
        edge_chars, pdf_chars, page_break = self.limits
        if doc.content_type != "pdf":
            return doc.markdown[:edge_chars]
        if doc.meta.get("pdf_first_page", "1") != "1":
            return ""
        # Printed timetables often state the edition below the first table, before the next page.
        parts = page_break.split(doc.markdown[:pdf_chars], maxsplit=2)
        return parts[1] if len(parts) > 1 else parts[0]

    def owned_fields(self, doc: Document) -> tuple[StatedPeriod, ...]:
        def corroborates(line: str, kind: str, key: str) -> bool:
            if not line or not (meta := parse_when(doc.meta.get(key, ""))):
                return False
            stated = self.labelled(line, complete=True)
            return bool(stated and stated.kind == kind and stated.period.label == meta.day)

        fields = owned_edge_lines(doc, self.limits[0], corroborates)
        if not fields:
            return ()
        # Quoted examples in the surrounding record cannot supply its publication date.
        return tuple(
            stated
            for pos, _, own in date_fields("", doc.markdown, standalone_links=False)
            if own and pos in fields and (stated := self.labelled(fields[pos], complete=True))
        )

    def byline_revision(self, doc: Document) -> Document:
        """Two dates in a byline can disambiguate the calendar day of a near-midnight revision."""
        if doc.content_type != "html" or r"\|" not in (opening := self.opening(doc)):
            return doc
        published = parse_when(doc.meta.get("published_time", ""))
        modified = parse_when(doc.meta.get("modified_time", ""))
        if not published or not modified:
            return doc
        if len(opening) < len(doc.markdown) and doc.markdown[len(opening)] != "\n":
            opening = opening.rpartition("\n")[0]
        # An author profile and optional handle preceding the dates are the page's byline.
        if author := doc.meta.get("author"):
            profile = rf"^\[{re.escape(author)}\]\([^()\s]+\)(?: \(\[@[^\]\n]+\]\([^()\s]+\)\))?$"
            opening = re.sub(profile, "Author", opening, flags=re.M)
        revisions = set()
        for _, line, own in date_fields("", opening):
            fields = line.split(r"\|")
            if (
                not own
                or len(fields) < 2
                or self.calendar(fields[0].strip()) != self.calendar(published.day)
            ):
                continue
            revision = self.labelled(fields[1].strip(), complete=True)
            if revision and revision.kind == "Updated":
                revisions.add(revision.period)
        if len(revisions) == 1:
            (day,) = revisions
            if (
                day.first == day.last
                and (visible := parse_when(day.label))
                and visible.overlaps(modified)
                and len(modified.day) == 10
                and published.day <= day.label != modified.day
            ):
                return doc.model_copy(update={"meta": {**doc.meta, "modified_time": day.label}})
        return doc

    def with_marked_dates(
        self, doc: Document, dates: tuple[StatedPeriod, ...]
    ) -> tuple[StatedPeriod, ...]:
        found = {d.kind: d for d in dates}
        title, opening = doc.title or "", self.opening(doc)
        pdf = doc.content_type == "pdf"
        markdown = opening if pdf else doc.markdown
        candidates = {
            pos: stated
            for pos, line, head in marked_edges(title, markdown, opening, self.limits[0], pdf=pdf)
            if (stated := self.labelled(line, complete=True))
            and stated.kind not in found
            and (head or stated.kind != "Effective")
        }
        if not candidates:
            return dates
        seen: dict[str, set[Period]] = {}
        eligible: dict[str, StatedPeriod] = {}
        for pos, line, own in date_fields(title, markdown):
            if stated := candidates.get(pos) or self.labelled(line):
                seen.setdefault(stated.kind, set()).add(stated.period)
                if own and pos in candidates:
                    eligible[stated.kind] = stated
        for kind in ("Published", "Updated", "Effective"):
            if not (added := eligible.get(kind)) or len(seen[kind]) != 1:
                continue
            if kind != "Effective" and (
                added.period.first.year < EARLIEST_YEAR
                or added.period.first > doc.fetched_at.date() + timedelta(days=1)
            ):
                continue
            # Supplemental publication and revision dates cannot displace an established reading.
            if chronological(found | {kind: added}):
                found[kind] = added
        return tuple(
            found[k]
            for k in ("Published", "Updated", "Effective", "Period", "Year ended")
            if k in found
        )
