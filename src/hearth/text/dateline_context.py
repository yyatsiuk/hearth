"""Identify the publisher's credits and self-references in the text used to date a page."""

from __future__ import annotations

import re
from collections.abc import Callable
from itertools import islice
from typing import TYPE_CHECKING

from hearth.text.dates import month_number
from hearth.text.links import clean_url

if TYPE_CHECKING:
    from hearth.models import Document

_LINK = r"\[[^\]\n]+\]\([^()\s]+\)"
_BOOK = re.compile(
    rf"^(?:- )?\*{{0,2}}Authors?:\*{{0,2}}[ \t]*\n"
    rf"(?P<credits>(?:\s*[-*] {_LINK},?[ \t]*\n)+)"
    r"\s*\*{0,2}Publisher:\*{0,2}[ \t]*\n(?:[^\n]*\n){1,8}?\s*ISBN:\s*[\d-]{10,}",
    re.M,
)
_PAPER = re.compile(
    rf"^#{{1,2}} (?P<title>[^\n]+)\n\s*(?P<credits>### {_LINK}(?:, {_LINK})+)"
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

    # ISBN and publisher identify a bibliographic field group; a linked story before
    # that group still owns its dates. Remove only the author links from date matching.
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
    return clean_url(link[1], doc.final_url) == page + ".pdf"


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
