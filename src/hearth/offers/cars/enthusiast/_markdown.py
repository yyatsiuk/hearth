"""Read the visible, labelled portions of Hearth Markdown without global link pairing."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

_LINK = re.compile(r"(?<!!)\[([^\[\]\n]+)\]\(([^\s()]+)\)")
_YEAR = re.compile(r"^(?:[\d,.]+k?[- ](?:mile|mi)\s+)?(?:18|19|20)\d{2}\s+\S", re.I)
_SECTION_END = re.compile(
    r"^(?:similar (?:lots|vehicles|listings|auctions)|related (?:lots|vehicles|auctions)|"
    r"(?:shipping (?:cost )?|auction (?:cost |fee )?|cost )?calculator|"
    r"(?:auction )?comments(?:\s*\(\d+\))?|bid(?:ding)? history|other auctions|"
    r"recent (?:lots|auctions)|recommended (?:lots|vehicles)|"
    r"more (?:vehicles|lots) from this auction|vehicle history reports?|"
    r"final price estimator)\s*:?$",
    re.I,
)
_LABEL = re.compile(r"^([A-Za-z][A-Za-z0-9 /#()&'-]{0,44}):\s*(.*)$")
_BOLD_LABEL = re.compile(r"^\*\*([^*]+)\*\*:?\s+(.*)$")
_MONEY_LABEL = re.compile(r"^(Sold for|Sold|Bid to|For Sale)\s+(\$.*|USD\s.*)$", re.I)
_TABLE_DIVIDER = re.compile(r":?-{2,}:?")


def clean(text: str) -> str:
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\\([\\*`_\[\]|<>&])", r"\1", text)
    text = re.sub(r"^\s*(?:#{1,6}\s+|[-*]\s+)", "", text)
    return " ".join(text.replace("`", "").split())


def label_key(text: str) -> str:
    return clean(text).rstrip(":").casefold()


def cells(line: str) -> tuple[str, ...]:
    if not line.startswith("|") or not line.endswith("|"):
        return ()
    return tuple(cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1]))


@dataclass(frozen=True)
class Label:
    name: str
    value: str
    line: int


@dataclass(frozen=True)
class Section:
    title: str
    start: int
    lines: tuple[str, ...]
    link: str | None = None
    columns: tuple[str, ...] = ()
    values: tuple[str, ...] = ()
    extra: tuple[Label, ...] = ()

    def labels(self, *names: str) -> tuple[Label, ...]:
        keys = frozenset(map(label_key, names))
        extras = tuple(item for item in self.extra if label_key(item.name) in keys)
        if self.columns:
            return extras + tuple(
                Label(clean(name), clean(value), self.start)
                for name, value in zip(self.columns, self.values, strict=True)
                if label_key(name) in keys
            )
        return extras + tuple(
            label
            for index, raw in enumerate(self.lines)
            for part in raw.split(" · ")
            if (label := _label(part, self.lines[index + 1 : index + 3], self.start + index, keys))
            is not None
        )

    def one(self, *names: str) -> Label | None:
        labelled = self.labels(*names)
        # Conflicting observations in one role are ambiguous until the publisher resolves them.
        return labelled[0] if len({label.value for label in labelled}) == 1 else None

    def visible(self) -> Iterator[tuple[int, str]]:
        yield from ((self.start + i, clean(line)) for i, line in enumerate(self.lines))

    def before(self, headings: frozenset[str]) -> "Section":
        for index, line in enumerate(self.lines):
            if label_key(line) in headings:
                return Section(
                    self.title, self.start, self.lines[:index], self.link, extra=self.extra
                )
        return self

    def named(self, heading: str) -> "Section | None":
        for index, line in enumerate(self.lines):
            if line.startswith("#") and label_key(line) == heading.casefold():
                level = len(line.split(" ", 1)[0])
                end = next(
                    (
                        offset
                        for offset, other in enumerate(self.lines[index + 1 :], index + 1)
                        if re.match(rf"^#{{1,{level}}}\s+", other)
                    ),
                    len(self.lines),
                )
                return Section(self.title, self.start + index, self.lines[index:end], self.link)
        return None


def _label(
    part: str, following: tuple[str, ...], number: int, keys: frozenset[str]
) -> Label | None:
    raw = part.strip()
    plain = clean(raw)
    table = cells(raw)
    match = _BOLD_LABEL.fullmatch(raw.removeprefix("- ")) or _LABEL.fullmatch(plain)
    narrative = _MONEY_LABEL.fullmatch(plain)
    if len(table) == 2:
        name, value = map(clean, table)
    elif match or narrative:
        parsed = match or narrative
        assert parsed is not None
        name, value = parsed[1].rstrip(":"), clean(parsed[2])
    else:
        name, value = plain.rstrip(":"), ""
    if label_key(name) not in keys:
        return None
    if not value and not table and len(following) and " · " not in raw:
        # Hearth may put a value on the next line. Never cross into another heading/label.
        candidate = next((line for line in following if line.strip()), "").strip()
        if not candidate.startswith(("#", "|", "- ", "* ", "**")) and not _LABEL.match(candidate):
            value = clean(candidate)
    return Label(name, value, number)


def split_product(markdown: str) -> tuple[str, tuple[str, ...], int]:
    lines = tuple(line.strip() for line in markdown.splitlines())
    for index, line in enumerate(lines[:40]):
        if line.startswith("*Product facts from "):
            return "\n".join(lines[: index + 1]), lines[index + 1 :], index + 2
    return "", lines, 1


def _cut(lines: tuple[str, ...], *, detail: bool = False) -> tuple[str, ...]:
    for index, line in enumerate(lines):
        if detail and _LINK.fullmatch(line):
            continue  # The detail's navigation includes a Vehicle History Report tab.
        if _SECTION_END.fullmatch(clean(line)):
            return lines[:index]
    return lines


def subjects(lines: tuple[str, ...], start: int) -> Iterator[Section]:
    lines = _cut(lines)
    headings = [
        (index, title)
        for index, line in enumerate(lines)
        if not cells(line) and _YEAR.match(title := clean(line))
    ]
    for index, (begin, title) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        yield Section(title, start + begin, lines[begin:end])


def detail_subject(
    lines: tuple[str, ...], start: int, matches: Callable[[str], bool], *, page_title: str | None
) -> Section | None:
    # A detail's H1 is the subject. Repeated plain title text can occur in the
    # gallery or in the lot description and does not start another vehicle.
    lines = _cut(lines, detail=True)
    headings = [
        (index, clean(line))
        for index, line in enumerate(lines)
        if line.startswith("# ") and matches(clean(line))
    ]
    if len(headings) == 1:
        begin, title = headings[0]
        end = next(
            (
                index
                for index, line in enumerate(lines[begin + 1 :], begin + 1)
                if line.startswith("# ") or (line.startswith("## ") and _YEAR.match(clean(line)))
            ),
            len(lines),
        )
        return Section(title, start + begin, lines[begin:end])
    if not headings and page_title and matches(clean(page_title)):
        return Section(clean(page_title), start, lines)
    matching = [section for section in subjects(lines, start) if matches(section.title)]
    return matching[0] if len(matching) == 1 else None


def _table_sections(
    lines: tuple[str, ...],
    start: int,
    locate: Callable[[str], str | None],
) -> Iterator[Section]:
    headers: tuple[str, ...] = ()
    for index, line in enumerate(lines):
        values = cells(line)
        if not values:
            headers = ()
            continue
        if all(_TABLE_DIVIDER.fullmatch(cell) for cell in values):
            headers = cells(lines[index - 1]) if index else ()
            continue
        if not headers or len(values) != len(headers):
            continue
        title = next((clean(value) for value in values if _YEAR.match(clean(value))), "")
        if title:
            yield Section(title, start + index, (line,), locate(line), headers, values)


def cards(
    lines: tuple[str, ...],
    start: int,
    origin: str,
    link_id: Callable[[str], str | None],
    *,
    unlinked: bool = False,
) -> Iterator[Section]:
    lines = _cut(lines)
    host = urlsplit(origin).netloc

    def locate(line: str) -> str | None:
        urls = {
            url
            for link in _LINK.finditer(line)
            if (address := link[2])
            and (url := f"https://{host}{address}" if address.startswith("/") else address)
            and link_id(url)
        }
        return next(iter(urls)) if len(urls) == 1 else None

    yield from _table_sections(lines, start, locate)
    for section in subjects(lines, start):
        own = section.lines
        link = locate(own[0])
        if link:
            own = _until_other_card(own, link_id(link), locate, link_id)
        if link is None:
            # A separate link is eligible only when this card explicitly supplies its same ID.
            identified = section.one("Lot Number", "Lot #", "Lot", "Stock Number", "Stock #")
            if identified:
                link = next(
                    (
                        url
                        for line in own[1:]
                        if (url := locate(line)) and link_id(url) == identified.value
                    ),
                    None,
                )
        if link or unlinked:
            yield Section(section.title, section.start, own, link)


def _until_other_card(
    lines: tuple[str, ...],
    card_id: str | None,
    locate: Callable[[str], str | None],
    link_id: Callable[[str], str | None],
) -> tuple[str, ...]:
    for index, line in enumerate(lines[1:], 1):
        if (link := locate(line)) and link_id(link) != card_id:
            return lines[:index]
    return lines


def linked_label(line: str, origin: str) -> tuple[str, str] | None:
    """Accept a line that is a single Markdown link, with an optional list marker."""
    if match := _LINK.fullmatch(line.strip().removeprefix("- ")):
        address = match[2]
        url = f"https://{urlsplit(origin).netloc}{address}" if address.startswith("/") else address
        return clean(match[1]), url
    return None
