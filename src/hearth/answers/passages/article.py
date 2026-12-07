"""Read an article label in a focused question, heading, or run of printed provisions."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.output.sections import fence_after_line, heading
from hearth.text.match_text import compatible

_DIGITS = "〇一二三四五六七八九"
_KANJI = _DIGITS + "零十百千"
_NUMBER = r"[0-9]+(?:[.-][0-9]+)*(?:[a-z])?|[ivxlcdm]+"
_WESTERN = re.compile(
    rf"(?:artículo|artikel|article|art)(?:\.\s*|\s+|(?=[0-9]))({_NUMBER})\.?(?=\s|$|[:\u2013\u2014])",
    re.I,
)
_JAPANESE = re.compile(rf"第\s*([0-9]+|[{_KANJI}]+)\s*[条條](?:の([0-9]+|[{_KANJI}]+))?")
_ROMAN = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN_VALUES = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000), strict=True))
_UNIT = {"千": 1000, "百": 100, "十": 10}
_CHAPTER = re.compile(rf"第\s*[0-9{_KANJI}]+\s*章")


def _kanji_number(value: str) -> str | None:
    value = value.replace("零", _DIGITS[0])
    if all(c in _DIGITS for c in value):
        return "".join(str(_DIGITS.index(c)) for c in value).lstrip("0") or "0"
    total, digit, previous = 0, 0, 10000
    for c in value:
        if c in _DIGITS:
            if digit or c == _DIGITS[0]:
                return None
            digit = _DIGITS.index(c)
        else:
            unit = _UNIT[c]
            if unit >= previous:
                return None
            total += (digit or 1) * unit
            previous, digit = unit, 0
    return str(total + digit)


def article_number(label: str, *, heading: bool = False) -> str | None:
    """Only an explicit unit introduces a numeral; a bare Roman word is never a reference."""
    text = compatible(label).strip()
    if match := _JAPANESE.match(text):
        if not heading and match.end() != len(text):
            return None
        values = [n if n.isascii() else _kanji_number(n) for n in match.groups() if n]
        return "の".join(n for n in values if n is not None) if None not in values else None
    match = _WESTERN.match(text)
    if not match or (not heading and match.end() != len(text)):
        return None
    value = match[1].upper()
    if value[0].isdecimal():
        return value.lower()
    if not _ROMAN.fullmatch(value):
        return None
    digits = [_ROMAN_VALUES[c] for c in value]
    return str(
        sum(-n if n < after else n for n, after in zip(digits, [*digits[1:], 0], strict=True))
    )


def article_id(label: str, *, heading: bool = False) -> tuple[str, str] | None:
    number = article_number(label, heading=heading)
    return ("article", number) if number is not None else None


@dataclass(frozen=True, slots=True)
class _Label:
    start: int
    text: str
    number: str | None = None
    level: int = 0


def _labels(markdown: str) -> Iterator[_Label]:
    """Printed provision labels and section boundaries, excluding examples and citations."""
    offset = 0
    fence = None
    caption = False
    for line in markdown.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        opened, fence = fence, fence_after_line(fence, line)
        if opened or fence or line.startswith(("    ", "\t")):
            caption = False
            continue
        if not line.strip():
            continue
        label = line.strip().removeprefix("**").removesuffix("**")
        has_caption, caption = caption, label.startswith("\u3014") and label.endswith("\u3015")
        if h := heading(label):
            yield _Label(start, h[1], article_number(h[1], heading=True), h[0])
        elif caption or _CHAPTER.match(label):
            yield _Label(start, label)
        elif label.startswith("第") or label.lower().startswith("art"):
            # The Japanese House prints a bracketed caption before an inline article.
            # A sentence merely starting with a reference is not a provision boundary.
            reference = (
                label.split(maxsplit=1)[0] if has_caption and label.startswith("第") else label
            )
            if number := article_number(reference):
                yield _Label(start, label, number)


def before_next_article(body: str) -> str:
    """A sibling in the same source can be a plain label following a Markdown heading."""
    for mark in _labels(body):
        if mark.start and mark.number is not None:
            return body[: mark.start].rstrip()
    return body


def printed_article(markdown: str, query: str, number: str) -> tuple[int, int] | None:
    """A plain label owns subordinate headings until the next article or enclosing section."""
    labels = list(_labels(markdown))
    if len({label.number for label in labels if label.number is not None}) < 2:
        return None
    matches = [i for i, label in enumerate(labels) if label.number == number and not label.level]
    # Parallel Japanese editions can print both 條 and 条. Only select a unique edition.
    if len(matches) > 1 and query.strip().endswith(("条", "條")):
        matches = [i for i in matches if query.strip()[-1] in labels[i].text.split()[0]]
    if len(matches) != 1:
        return None
    i = matches[0]
    level = next((mark.level for mark in reversed(labels[:i]) if mark.level), 1)
    end = next(
        (m.start for m in labels[i + 1 :] if m.number or m.level <= level),
        len(markdown),
    )
    return labels[i].start, end
