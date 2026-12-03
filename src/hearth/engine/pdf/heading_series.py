"""Use a printed series' typeface and numbering to fill gaps in a PDF's outline."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.engine.pdf.outline import Heading, Item, split_block
from hearth.engine.pdf.structure import Line, TextBlock, clean_text, heading_level, structured_text
from hearth.text.period_text import YEAR

_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(\.|\s+[-\u2013\u2014])?\s+(?=[^\W\d_])")
_BARE_NUMBER = re.compile(r"\d+(?:\.\d+)*\.?$")
_LETTER = re.compile(r"^([A-Z])\.\s+(?=[^\W\d_])")
_NAMED = re.compile(r"^([^\W\d_]+)\s+(\d+)(?=\s*[:.]|\s*$)")
_WEIGHT = re.compile(r"bold|medi|black|blk|demi|heavy", re.I)


def _numbering(text: str) -> tuple[str, str] | None:
    """A scheme and its printed ordinal; 1., 1.1 and 1.1.1 denote different depths."""
    if match := _NUMBER.match(text):
        number, separator = match.groups()
        if separator or "." in number:
            punctuation = "dash" if separator and separator != "." else "dot"
            return f"decimal-{number.count('.')}-{punctuation}", number
    if match := _LETTER.match(text):
        return "letter", match[1]
    if match := _NAMED.match(text):
        return f"named-{match[1].casefold()}", match[2]
    return None


type _Face = tuple[str, int, int]


def _face(line: Line) -> _Face | None:
    span = max(line.spans, key=lambda s: len(s.text.strip()), default=None)
    if not span or not span.text.strip():
        return None
    return span.font, round(span.size * 2), span.flags & 16


def _wrapped(first: TextBlock, second: TextBlock, body: float, title: str) -> bool:
    if len(second.lines) != 1 or not first.lines or len(first.lines) > 3:
        return False
    a, b = first.lines[-1], second.lines[0]
    size = first.size
    if size < body * 1.3 or not 0.45 * size <= b.bbox[1] - a.bbox[1] <= 1.45 * size:
        return False
    face = _face(a)
    if face is None or face != _face(b) or _numbering(b.text) or _numbering(first.lines[0].text):
        return False
    # One title may be split into separately centred lines, even capitalised ones. The
    # metadata confirms that case; otherwise a lower-case continuation needs alignment.
    combined = clean_text(first.text + " " + second.text).casefold()
    if title and combined in title:
        return True
    return (
        bool(face[2] or _WEIGHT.search(face[0]))
        and b.text[:1].islower()
        and not a.text.endswith((".", "!", "?", ":"))
        and len(combined.split()) <= 25
        and (abs(a.bbox[0] - b.bbox[0]) <= size or a.bbox[0] <= b.bbox[0] < a.bbox[2])
    )


def join_display_lines(items: tuple[Item, ...], body: float, title: str) -> tuple[Item, ...]:
    result: list[Item] = []
    for item in items:
        previous = result[-1] if result else None
        if (
            isinstance(previous, TextBlock)
            and isinstance(item, TextBlock)
            and _wrapped(previous, item, body, title)
        ):
            a, b = previous.bbox, item.bbox
            result[-1] = TextBlock(
                bbox=(min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])),
                lines=previous.lines + item.lines,
            )
        else:
            result.append(item)
    return tuple(result)


def cover_year_line(title: Item, label: TextBlock, body: float) -> bool:
    """An edition label tucked under the cover title with just the year in display type."""
    block = title.source if isinstance(title, Heading) else title
    if not isinstance(block, TextBlock) or heading_level(block, body) != 1 or len(label.lines) != 1:
        return False
    spans = [s for s in label.lines[0].spans if s.text.strip()]
    if len(spans) < 2 or not re.fullmatch(YEAR, spans[-1].text.strip()):
        return False
    # An ordinary section can also emphasize a year, as in "Revenue in 2025".
    lead_in = clean_text("".join(s.text for s in spans[:-1])).casefold()
    if lead_in not in {"for use in", "edition", "edition for"}:
        return False
    year = spans[-1]
    return (
        max(s.size for s in spans[:-1]) * 1.3 <= year.size < block.size
        and abs(label.bbox[0] - block.bbox[0]) <= body * 0.5
        and 0 <= label.bbox[1] - block.bbox[3] <= body * 0.5
    )


@dataclass(frozen=True, slots=True)
class _Member:
    page: int
    offset: int
    length: int
    number: str
    title: str
    tail: str
    level: int
    bookmarked: bool


def _title_lines(block: TextBlock, face: _Face) -> int:
    count = 1
    for before, line in zip(block.lines, block.lines[1:4], strict=False):
        if (
            line.bbox[1] <= before.bbox[1]
            or _face(line) != face
            or _numbering(line.text)
            or _BARE_NUMBER.fullmatch(line.text)
            or line.bbox[1] - before.bbox[1] > face[1] * 0.8
        ):
            break
        count += 1
    return count


def _adjacent(kind: str, members: list[_Member]) -> bool:
    # Two unbookmarked labels must be consecutive (B, C or 2.1, 2.2). Isolated numbered
    # statements in an otherwise unrelated large face do not establish a heading series.
    numbers = {m.number for m in members}
    if kind == "letter":
        return any(chr(ord(n) + 1) in numbers for n in numbers)
    for number in numbers:
        prefix, dot, final = number.rpartition(".")
        if len(final) < 8 and f"{prefix}{dot}{int(final) + 1}" in numbers:
            return True
    return False


def _part_of_title(label: TextBlock, following: Item | None) -> bool:
    if not isinstance(following, Heading) or following.source is None:
        return False
    if len(label.lines) != 1 or not _NAMED.fullmatch(label.lines[0].text):
        return False
    # A bare chapter number can sit just above its separately bookmarked title (pdf-cam).
    a, b, size = label.bbox, following.source.bbox, label.size
    aligned = abs(a[0] - b[0]) < size or abs((a[0] + a[2]) - (b[0] + b[2])) < size * 2
    return aligned and -size * 0.25 <= b[1] - a[3] <= size * 2


class HeadingSeries:
    """Retain candidates as pages stream in. A later peer can confirm an earlier heading."""

    def __init__(self, *, bookmarked: bool) -> None:
        self.bookmarked = bookmarked
        self.groups: dict[tuple[str, _Face], list[_Member]] = defaultdict(list)

    def observe(
        self,
        page: int,
        offset: int,
        item: Item,
        rendered: str,
        body: float,
        level: int,
        following: Item | None,
    ) -> None:
        if not rendered or not (scheme := _numbering(rendered.lstrip("# "))):
            return
        marked = isinstance(item, Heading)
        block = item.source if isinstance(item, Heading) else item
        if (
            not isinstance(block, TextBlock)
            or not block.lines
            or not (face := _face(block.lines[0]))
        ):
            return
        kind, number = scheme
        if isinstance(item, Heading):
            title, tail = item.text, ""
        else:
            # Body-size bold subheads can match a bookmark, but a free-standing series
            # needs a weight and size change, or a heading the existing reader had found.
            heavy = bool(face[2] or _WEIGHT.search(face[0]))
            prominent = face[1] / 2 >= body * 1.08
            count = _title_lines(block, face)
            standalone_name = kind.startswith("named-") and count == len(block.lines)
            if not standalone_name:
                emphasized = level or heavy or (self.bookmarked and prominent)
                if not emphasized or (not self.bookmarked and not prominent):
                    return
            if ".." in block.lines[0].text or _part_of_title(block, following):
                return
            # split_headings already joined a number and title printed side by side.
            if _BARE_NUMBER.fullmatch(block.lines[0].text):
                return
            head, *rest = split_block(block, count)
            # A printed hyphen at the line edge can be part of a compound (off-premises).
            title = " ".join(head.text.replace("-\n", "-").split())
            if len(title.split()) > 30:
                return
            tail = structured_text(rest[0], body) if rest else ""
        member = _Member(page, offset, len(rendered), number, title, tail, level, marked)
        self.groups[kind, face].append(member)

    def _runs(self) -> Iterator[tuple[str, list[_Member]]]:
        # A book and its appendix can both start at 1 in the same typeface. Only an
        # increasing run supplies sibling levels; compare 2.9 and 2.10 component by component.
        for (kind, _), members in self.groups.items():
            start = 0
            previous: tuple[tuple[int, str], ...] = ()
            for i, member in enumerate(members):
                parts = (part.lstrip("0") for part in member.number.split("."))
                ordinal = tuple((len(part), part) for part in parts)
                if ordinal <= previous:
                    yield kind, members[start:i]
                    start = i
                previous = ordinal
            yield kind, members[start:]

    def apply(self, pages: Sequence[str]) -> list[str]:
        edits: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
        for kind, run in self._runs():
            members = run
            if len(members) < 2:
                continue
            levels = [m.level for m in members if m.bookmarked]
            if not levels:
                if kind.startswith("named-"):
                    # Printed captions are numbered too. Only an existing, free-standing
                    # display heading can lend its level to an unbookmarked named series.
                    members = [m for m in members if not m.tail]
                    if not any(m.level for m in members):
                        continue
                elif self.bookmarked:
                    continue
                if not _adjacent(kind, members):
                    continue
                levels = [m.level for m in members if m.level]
            level = min(levels, default=2)
            for m in members:
                text = "#" * level + " " + m.title
                if m.tail:
                    text += "\n\n" + m.tail
                if pages[m.page][m.offset : m.offset + m.length] != text:
                    edits[m.page].append((m.offset, m.length, text))
        result = list(pages)
        for page, patches in edits.items():
            text = pages[page]
            start = 0
            parts: list[str] = []
            for offset, length, replacement in sorted(patches):
                parts.extend((text[start:offset], replacement))
                start = offset + length
            result[page] = "".join([*parts, text[start:]])
        return result
