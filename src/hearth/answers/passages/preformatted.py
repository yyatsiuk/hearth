"""Source-positioned excerpts of a plain-text document printed inside a Markdown fence."""

import hashlib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.answers.passages.blocks import Block, Heading, is_list_item, prefix
from hearth.answers.passages.sentences import prose_parts
from hearth.answers.passages.spelling import bounded, grouped_digits, has_attached_number
from hearth.engine.content import word_count
from hearth.output.sections import fence_after_line
from hearth.text.match_text import compatible

_RULE = re.compile(r"[-=+_|: \t]{3,}\Z")
_COLUMNS = re.compile(r"(?<=\S) {2,}(?=\S)")
# A field-looking line inside an assigned multiline string is program data.
_STRING_ASSIGNMENT = re.compile(r"""(?m)^[ \t]*[\w.]+[ \t]*=[ \t]*[rRfFbBuU]*(?:"{3}|'{3}|`)""")
_FIELD = re.compile(r"\s*[^:\n]{1,24}:\s")
# Several short stanzas often form one printed heading or address. Keep that context
# local even when the caller has enough room for several independent passages.
_CONTEXT_CHARS = 480


@dataclass(frozen=True, slots=True)
class _Line:
    number: int
    text: str
    start: int
    word: int
    words: int


def _lines(block: Block, start: int, end: int) -> list[_Line]:
    word = block.word_start + word_count(block.text[:start])
    lines = []
    for number, raw in enumerate(block.text[start:end].splitlines(keepends=True)):
        text = raw.rstrip("\r\n")
        words = word_count(text)
        if text.strip():
            lines.append(_Line(number, text, start, word, words))
        start += len(raw)
        word += words
    return lines


def _stanzas(lines: Sequence[_Line]) -> Iterator[Sequence[_Line]]:
    start = 0
    for i in range(1, len(lines)):
        if lines[i].number > lines[i - 1].number + 1:
            yield lines[start:i]
            start = i
    if start < len(lines):
        yield lines[start:]


def _length(first: _Line, last: _Line) -> int:
    return last.start + len(last.text) - first.start


def _standalone(stanza: Sequence[_Line]) -> bool:
    # A field ending in a period still belongs with the fields around it. An ordinary
    # prose paragraph stands on its own, as in the original archive-transcript reader.
    return (
        len(stanza) > 4
        or _RULE.fullmatch(stanza[0].text.strip()) is not None
        or (
            not _FIELD.match(stanza[0].text)
            and stanza[-1].text.rstrip().endswith((".", "!", "?"))
            and sum(line.words for line in stanza) >= 5
        )
    )


def _groups(lines: Sequence[_Line], room: int) -> Iterator[Sequence[_Line]]:
    pending: list[_Line] = []
    for stanza in _stanzas(lines):
        standalone = _standalone(stanza)
        # A lone heading introduces the paragraph below it.
        if len(pending) == 1 and standalone and not _RULE.fullmatch(stanza[0].text.strip()):
            yield (*pending, *stanza)
            pending = []
            continue
        if pending and (standalone or _length(pending[0], stanza[-1]) > min(_CONTEXT_CHARS, room)):
            yield pending
            pending = []
        if standalone:
            yield stanza
        else:
            pending.extend(stanza)
    if pending:
        yield pending


def _row_end(lines: Sequence[_Line], i: int, first: int) -> int:
    header = lines[i].text.expandtabs()
    data = lines[first].text
    listed = not is_list_item(header.lstrip()) and is_list_item(data.lstrip())
    cuts = tuple(m.end() - 1 for m in _COLUMNS.finditer(header))
    # A sequence of equally spaced option codes or numbers need not have a header.
    # Look for a printed label or an explicit underline above the data.
    if first == i + 1 and not header.lstrip()[0].isalpha() and not listed:
        return first
    if not listed and not cuts and any(word.isdecimal() for word in data.split()):
        cuts = tuple(m.end() - 1 for m in re.finditer(r"(?<=\S) +(?=\S)", header))
    end = first
    while end < len(lines) and lines[end].number - lines[end - 1].number <= 2:
        row = lines[end].text.expandtabs()
        if listed:
            if not is_list_item(row.lstrip()):
                break
        elif not (
            cuts
            and row[: cuts[0]].strip()
            and row[cuts[-1] + 1 :].strip()
            and all(c < len(row) - 1 and row[c] == " " for c in cuts)
        ):
            break
        end += 1
    return end


def _tables(lines: Sequence[_Line]) -> Iterator[tuple[int, int, int]]:
    """Identify a header by the column boundaries or list markers in the following rows."""
    i = 0
    while i + 2 < len(lines):
        first = i + 1 + bool(_RULE.fullmatch(lines[i + 1].text.strip()))
        end = _row_end(lines, i, first)
        if end - first >= 2:
            yield i, first, end
            i = end
        else:
            i += 1


def _rows(block: Block, header: _Line, rows: Sequence[_Line], room: int) -> Iterator[Block]:
    # Indented Markdown preserves columns and lets the table renderer repeat the header
    # after a gap. Share its identity without copying a wide header into every row key.
    label = "    " + header.text
    heading = Heading(
        -1 - block.start - header.start,
        7,
        header.text,
        label,
        header.word,
        header.words,
        table=True,
    )
    key = hashlib.blake2s(label.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    # Leave room for the indentation and a continuation mark on a partial row.
    available = max(1, room - len(label) - len("\n    "))
    for line in rows:
        word = line.word
        parts = (
            ((0, line.text),)
            if len(line.text) <= available
            else prose_parts(line.text, max(1, available - 2))
        )
        for at, piece in parts:
            text = ("    … " if at else "    ") + piece
            words = word_count(piece)
            yield Block(
                text,
                "table",
                block.start + line.start + at,
                word,
                words,
                (*block.path, heading),
                joiner="\n",
                source=key + ":" + text,
            )
            word += words


def _quote(block: Block, marker: str, text: str, start: int, word: int) -> Block:
    fenced = f"{marker}\n{text}\n{marker}"
    return Block(
        fenced, "code", block.start + start, word, word_count(text), block.path, source=fenced
    )


def _chunks(block: Block, lines: Sequence[_Line], marker: str, room: int) -> Iterator[Block]:
    i = 0
    while i < len(lines):
        first = last = lines[i]
        i += 1
        while i < len(lines) and _length(first, lines[i]) <= room:
            last = lines[i]
            i += 1
        text = block.text[first.start : last.start + len(last.text)]
        if len(text) <= room:
            yield _quote(block, marker, text, first.start, first.word)
        else:
            # Some printers wrap at every margin, others leave a whole paragraph on one line.
            word = first.word
            for at, piece in prose_parts(text, room):
                yield _quote(block, marker, piece, first.start + at, word)
                word += word_count(piece)


def _parts(block: Block, lines: list[_Line], marker: str, room: int) -> Iterator[Block]:
    body_room = room - 2 * len(marker) - 2
    start = 0
    for header, first, end in _tables(lines):
        for group in _groups(lines[start:header], body_room):
            yield from _chunks(block, group, marker, body_room)
        if _length(lines[header], lines[end - 1]) <= body_room:
            yield from _chunks(block, lines[header:end], marker, body_room)
        else:
            yield from _rows(block, lines[header], lines[first:end], room)
        start = end
    for group in _groups(lines[start:], body_room):
        yield from _chunks(block, group, marker, body_room)


def preformatted_parts(
    block: Block, limit: int, *, chunk_chars: int | None = None
) -> tuple[Block, ...]:
    if block.kind != "code":
        return ()
    room = limit - len(prefix(None, block))
    if len(block.text) <= room:
        return ()
    if chunk_chars is not None:
        room = min(room, chunk_chars)
    opening, _, rest = block.text.partition("\n")
    body, newline, closing = rest.rpartition("\n")
    marker = fence_after_line(None, opening)
    if (
        not marker
        or opening.strip() != marker
        or not newline
        or fence_after_line(marker, closing)
        or room <= 2 * len(marker) + 2
        or _STRING_ASSIGNMENT.search(body)
    ):
        return ()
    start = len(opening) + 1
    lines = _lines(block, start, start + len(body))
    return tuple(_parts(block, lines, marker, room))


# Compound references retain punctuation that the ordinary word matcher can split.
_REFERENCE = re.compile(r"\w+(?:[-./:]\w+|\(\w+\))*")


def _reference_match(query: str, page: Sequence[Block], limit: int) -> re.Pattern[str] | None:
    if not any(c.isdecimal() for c in query):
        return None
    # An amount beside a unit ranks as a complete number, including in a printed fence.
    if grouped_digits(query.strip()).isdecimal() and any(has_attached_number(b.text) for b in page):
        return None
    refs = {
        m[0]
        for m in _REFERENCE.finditer(query)
        if any(c.isdecimal() for c in m[0]) and not m[0].isdecimal()
    }
    # A caller can paste a spaced row label, include a reference within a question,
    # or supply just the beginning of a compound reference. Try those in that order.
    whole = r"\s+".join(re.escape(w) for w in query.strip().split())
    names = "|".join(map(re.escape, sorted(refs, key=lambda s: (-len(s), s))))
    end = r"[\w/-]|[.:]\w|\(\w"
    for value, boundary in ((whole, end), (names, end), (names, r"\w")):
        if value:
            pattern = re.compile(bounded(value, left=r"[\w./-]", right=boundary), re.I)
            if any(
                pattern.search(compatible(b.text)) and len(b.text) + len(prefix(None, b)) <= limit
                for b in page
            ):
                return pattern
    return None


def _code_lines(block: Block, query: str, limit: int) -> tuple[Block, ...]:
    if block.kind != "code" or len(block.text) <= limit:
        return ()
    opening, _, rest = block.text.partition("\n")
    body, _, closing = rest.rpartition("\n")
    fence = fence_after_line(None, opening)
    if not fence or opening.strip() == fence or closing.strip() != fence:
        return ()
    # A named setting can sit deep inside an otherwise indivisible program.
    words = re.findall(r"(?<![\w-])[A-Za-z][\w.-]*(?<![.-])", query)
    names = [w for w in words if len(words) == 1 or re.search(r"[_-]|[a-z][A-Z]|\.", w)]
    if not names:
        return ()
    # In a transcript a bare word can be ordinary prose. Only lift it as a setting or call.
    bound = (
        r"(?=\s*[:=(\[])" if len(names) == 1 and names[0].islower() and names[0].isalpha() else ""
    )
    match = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)" + bound)
    result = []
    lines = _lines(block, len(opening) + 1, len(opening) + 1 + len(body))
    for i, line in enumerate(lines):
        if not match.search(line.text):
            continue
        end = line.start + len(line.text)
        # A multiline assignment keeps the next few lines including a short closing delimiter.
        if line.text.rstrip().endswith(("(", "[", "{", "=")):
            for following in lines[i + 1 : i + 5]:
                candidate = following.start + len(following.text)
                if candidate - line.start + len(opening) + len(fence) + 2 > limit:
                    break
                end = candidate
                if following.text.rstrip().endswith((")", "]", "}")):
                    break
        contents = block.text[line.start : end]
        text = f"{opening}\n{contents}\n{fence}"
        result.append(
            Block(
                text,
                "code",
                block.start + line.start,
                line.word,
                word_count(contents),
                block.path,
                source=text,
                read_anchor=line.text,
            )
        )
    return tuple(result)


def prepare_preformatted(
    page: tuple[Block, ...], query: str, limit: int
) -> tuple[tuple[Block, ...], re.Pattern[str] | None]:
    """Expand printable fences and recognize references that occur in those excerpts."""
    expanded: list[Block] = []
    printed: list[Block] = []
    for block in page:
        parts = preformatted_parts(block, limit) or _code_lines(block, query, limit)
        expanded.extend(parts or (block,))
        printed.extend(parts)
    return (tuple(expanded), _reference_match(query, printed, limit)) if printed else (page, None)
