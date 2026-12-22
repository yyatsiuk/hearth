"""Shorter link addresses in the page text a reply shows (DESIGN section 8, Shorter links).

Over 124 real `scrape` replies 37% of the characters were link addresses: footnote marks that
point back at the page itself, and the page's own host repeated in front of every link. A reply
with a query has 4,600 characters, so the addresses pushed out the answer. The stored document
keeps absolute links (DESIGN section 5); only the text of one reply is written shorter, and the
reply's header says how to read the short form once.

An edit is a position in the stored text, so a continuation from a printed offset is exact.

Quoted passages also drop the address of a footnote mark that points into the same page, in
every reply that quotes them, `evidence`, `search` and the command line included.
"""

import re
from bisect import bisect_left
from dataclasses import dataclass, replace
from typing import NamedTuple
from urllib.parse import SplitResult, urlsplit

from hearth.output.sections import InlineLink, fence_after_line, inline_links
from hearth.reply_memo import per_reply
from hearth.text.urls import route_fragment

_DEFAULT_PORTS = {"http": 80, "https": 443}
_UNUSABLE = re.compile(r"[\s\\]")
# A label left at the start of a line would turn into a heading, list item, quote or rule.
_BLOCK_MARK = re.compile(r"(?:#{1,6}|[>+*-]|\d+[.)]|[-=~`_*]{3,})(?:\s|$)")
# All a footnote mark shows: a number, a letter or "note 3", in square brackets or not.
_FOOTNOTE_MARK = re.compile(r"(\[)?\s*(?:\d+|[a-z]|note\s+\d+)\s*(?(1)\])", re.I)


@dataclass(frozen=True, slots=True)
class LinkEdit:
    """`text[start:end]` is one link; `text` is how a reply writes it."""

    start: int
    end: int
    text: str
    same_page: bool


class Shortened(NamedTuple):
    text: str
    rooted: bool  # some address now starts at the root of the page's own origin
    same_page: bool  # some link to the page itself now shows its label only


def _origin(parts: SplitResult) -> str:
    """`scheme://host[:port]` with the default port and the case of the host removed."""
    port = parts.port
    shown = f":{port}" if port and port != _DEFAULT_PORTS.get(parts.scheme) else ""
    return f"{parts.scheme}://{(parts.hostname or '').lower()}{shown}"


def _parts(address: str) -> SplitResult | None:
    if _UNUSABLE.search(address):
        return None
    try:
        parts = urlsplit(address)
        parts.port  # noqa: B018 - a bad port raises here
    except ValueError:
        return None
    ok = parts.scheme in _DEFAULT_PORTS and parts.hostname and "@" not in parts.netloc
    return parts if ok else None


def _page_key(parts: SplitResult, origin: str) -> str:
    """The page an address shows: a plain anchor is the same page, a client-side route is not."""
    query = f"?{parts.query}" if parts.query else ""
    route = route_fragment(parts.fragment)
    return origin + (parts.path or "/") + query + (f"#{route}" if route else "")


@dataclass(frozen=True, slots=True)
class PageLinks:
    """What is the page itself and what is its own origin, for one reply."""

    pages: frozenset[str]
    origin: str
    passages: bool = False  # quoted passages: a footnote mark into the page loses its address
    marks_only: bool = False  # and no other link is written shorter

    @classmethod
    def of(cls, requested: str, final: str) -> "PageLinks":
        pages = {_page_key(p, _origin(p)) for url in (requested, final) if (p := _parts(url))}
        landed = _parts(final) or _parts(requested)
        return cls(frozenset(pages), _origin(landed) if landed else "")

    @classmethod
    def footnotes(cls, requested: str, final: str) -> "PageLinks":
        """For passages that otherwise keep their addresses."""
        return replace(cls.of(requested, final), origin="", passages=True, marks_only=True)

    def quoting(self) -> "PageLinks":
        """The same page, for the passages a reply quotes."""
        return replace(self, passages=True)


def _address(target: str) -> tuple[str, str] | None:
    """The address in a link's parentheses and what follows it (a title)."""
    target = target.lstrip()
    if target.startswith("<"):
        close = target.find(">")
        return (target[1:close], target[close + 1 :]) if close > 0 else None
    address, gap, rest = target.partition(" ")
    return (address, gap + rest) if address else None


def _plain_label(label: str, following: str) -> str:
    """A label as text: `\\[38\\]` is `[38]`, unless a `(` after it would make that a link."""
    return label if following in {"(", "["} else label.replace("\\[", "[").replace("\\]", "]")


def _footnote(label: str, address: str, links: PageLinks) -> bool:
    """Whether a link shows only a footnote mark and leads to a place in this page."""
    shown = label.replace("\\[", "[").replace("\\]", "]").strip()
    if not _FOOTNOTE_MARK.fullmatch(shown):
        return False
    if address.startswith("#"):
        return len(address) > 1 and not route_fragment(address[1:])
    parts = _parts(address)
    return bool(parts and parts.fragment and _page_key(parts, _origin(parts)) in links.pages)


def _label_only(link: InlineLink, line: str) -> tuple[str, bool] | None:
    """A link into this page as its label alone; None keeps the link."""
    # An empty label is a bare icon: dropping it leaves nothing to read. A label that
    # starts the line would become markup once its brackets are gone.
    blank = not line[: link.start].strip()
    if not link.label.strip() or (blank and _BLOCK_MARK.match(link.label.lstrip())):
        return None
    return _plain_label(link.label, line[link.end : link.end + 1]), True


def _mark_only(link: InlineLink, line: str) -> tuple[str, bool] | None:
    """A footnote link as its mark: a bare `1` after `400.` or a word keeps brackets."""
    before = line[: link.start][-1:]
    if before.strip() and before not in "([" and not link.label.startswith(("[", "\\[")):
        following = line[link.end : link.end + 1]
        return _plain_label(f"\\[{link.label}\\]", following), True
    return _label_only(link, line)


def _own_text(link: InlineLink, line: str, links: PageLinks) -> tuple[str, bool] | None:
    if link.image or not (found := _address(link.target)):
        return None
    address, rest = found
    if links.passages and _footnote(link.label, address, links):
        return _mark_only(link, line)
    if links.marks_only or not (parts := _parts(address)):
        return None
    origin = _origin(parts)
    if _page_key(parts, origin) in links.pages:
        return _label_only(link, line)
    if not links.origin or origin != links.origin:
        return None
    rooted = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    rooted += f"#{parts.fragment}" if parts.fragment else ""
    # "//x" would read as an address on another host.
    return None if rooted.startswith("//") else (f"[{link.label}]({rooted}{rest})", False)


def _own_links(line: str, links: PageLinks) -> tuple[tuple[int, int, str, bool], ...]:
    """The links of one line that a reply writes shorter, at their places within it."""
    return tuple(
        (link.start, link.end, own[0], own[1])
        for link in inline_links(line)
        if (own := _own_text(link, line, links))
    )


@per_reply
def link_edits(text: str, links: PageLinks) -> tuple[LinkEdit, ...]:
    """The links of `text` that a reply writes shorter, never inside code, in order."""
    if "](" not in text or (not links.pages and not links.origin):
        return ()
    edits: list[LinkEdit] = []
    fence: str | None = None
    base = 0
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        was_fenced = fence is not None
        fence = fence_after_line(fence, bare)
        if not was_fenced and fence is None and "](" in bare:
            edits.extend(
                LinkEdit(base + start, base + end, short, same_page)
                for start, end, short, same_page in _own_links(bare, links)
            )
        base += len(line)
    return tuple(edits)


def _apply(text: str, edits: tuple[LinkEdit, ...], start: int, end: int) -> Shortened:
    """`text[start:end]` with the edits that lie wholly inside it."""
    first = bisect_left(edits, start, key=lambda e: e.start)
    out: list[str] = []
    at = start
    rooted = same_page = False
    for edit in edits[first:]:
        if edit.end > end:
            break
        out.append(text[at : edit.start])
        out.append(edit.text)
        at = edit.end
        same_page |= edit.same_page
        rooted |= not edit.same_page
    out.append(text[at:end])
    return Shortened("".join(out), rooted, same_page)


def shorten(text: str, links: PageLinks) -> Shortened:
    return _apply(text, link_edits(text, links), 0, len(text))


def shown_part(text: str, edits: tuple[LinkEdit, ...], start: int, end: int) -> Shortened:
    return _apply(text, edits, start, end)


def reach(edits: tuple[LinkEdit, ...], offset: int, budget: int, length: int) -> int:
    """The last position at which `text[offset:position]`, shortened, still has `budget` characters.

    The position is never inside an edit: half a link is not shown shorter.
    """
    used = 0
    at = offset
    for edit in edits[bisect_left(edits, offset, key=lambda e: e.start) :]:
        plain = edit.start - at
        if used + plain > budget:
            return at + budget - used
        used += plain
        if used + len(edit.text) > budget:
            return edit.start
        used += len(edit.text)
        at = edit.end
    return min(length, at + budget - used)


def inside_edit(edits: tuple[LinkEdit, ...], position: int) -> bool:
    """Whether a cut at `position` would split a link that a reply writes shorter."""
    i = bisect_left(edits, position, key=lambda e: e.start)
    return i > 0 and edits[i - 1].start < position < edits[i - 1].end


def link_note(origin: str, use: Shortened) -> str:
    """The header line that says, once, how to read the short form."""
    parts = []
    if use.rooted:
        parts.append(f"links starting with / are on {origin}")
    if use.same_page:
        parts.append("links to this page show only their text")
    if not parts:
        return ""
    return parts[0][0].upper() + parts[0][1:] + "".join(f"; {p}" for p in parts[1:]) + "."


# --- the room a passage reply fills -------------------------------------------------------
# Passages are chosen from the stored text, so ranking sees the words it always saw; only the
# room they may fill grows, by the page's own ratio of stored to shown characters. The reply is
# then checked against the budget the caller asked for, as shown.


@dataclass(frozen=True, slots=True)
class Room:
    links: PageLinks | None = None
    scale: float = 1.0

    @classmethod
    def for_page(cls, markdown: str, links: PageLinks | None) -> "Room":
        if links is None:
            return cls()
        shown = len(shorten(markdown, links).text)
        return cls(links, len(markdown) / shown) if 0 < shown < len(markdown) else cls()

    def grow(self, chars: int) -> int:
        """The stored characters that fill `chars` shown ones on this page."""
        return round(chars * self.scale)

    def size(self, text: str) -> int:
        """The length of `text` as the reply shows it."""
        return len(shorten(text, self.links).text) if self.links else len(text)

    def show(self, text: str) -> Shortened:
        return shorten(text, self.links) if self.links else Shortened(text, False, False)

    def adjusted(self, shown: int, allowed: int) -> "Room | None":
        """The room after a selection filled `shown` of `allowed` shown characters.

        None when there is nothing left to learn: it fits and fills most of the budget, or the
        stored text was already the smaller one.
        """
        if self.links is None or shown <= 0:
            return None
        scale = max(1.0, self.scale * allowed / shown * 0.99)
        return Room(self.links, scale) if abs(scale - self.scale) > 0.02 else None
