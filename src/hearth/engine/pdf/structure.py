"""Recover conservative structure from positioned PDF text lines."""

import re
from collections import Counter

from pydantic import BaseModel, ConfigDict

_MONO_NAMES = ("courier", "mono", "consolas", "menlo", "cmtt", "lmtt")


def monospaced(font: str, flags: int) -> bool:
    # Some PDFs omit the monospace flag even for Courier (pdf-bitcoin).
    return bool(flags & 8) or any(name in font.lower() for name in _MONO_NAMES)


class _Value(BaseModel):
    model_config = ConfigDict(frozen=True)


class Span(_Value):
    bbox: tuple[float, float, float, float]
    text: str
    size: float
    font: str = ""
    flags: int = 0


class Line(_Value):
    bbox: tuple[float, float, float, float]
    spans: tuple[Span, ...]
    numeric_fields: tuple[tuple[float, float, str], ...] = ()  # Positioned parts of a tight row.

    figure_words: tuple[tuple[float, float, str], ...] = ()

    @property
    def text(self) -> str:
        text = "".join(span.text for span in self.spans).strip()
        # Some symbol fonts expose their character code instead of the painted arrow.
        # Only a separate leading Wingdings marker followed by text starts a list item.
        if text.startswith("¾ ") and self.spans[0].text.strip() == "¾":
            face = self.spans[0].font.split("+")[-1].partition("-")[0].casefold()
            if face == "wingdings":
                return "•" + text[1:]
        return text


class TextBlock(_Value):
    bbox: tuple[float, float, float, float]
    lines: tuple[Line, ...] = ()

    @property
    def text(self) -> str:
        return "\n".join("".join(s.text for s in line.spans) for line in self.lines)

    @property
    def size(self) -> float:
        return max((s.size for line in self.lines for s in line.spans), default=0)

    @property
    def code(self) -> bool:
        spans = tuple(s for line in self.lines for s in line.spans)
        mono = sum(len(s.text) for s in spans if monospaced(s.font, s.flags))
        return len(self.lines) > 1 and mono > sum(len(s.text) for s in spans) * 0.65


def body_size(blocks: tuple[TextBlock, ...]) -> float:
    sizes: Counter[float] = Counter()
    for block in blocks:
        for line in block.lines:
            for span in line.spans:
                sizes[round(span.size)] += len(span.text)
    return max(1, sizes.most_common(1)[0][0]) if sizes else 11


def _strong(line: Line, body: float) -> bool:
    spans = tuple(s for s in line.spans if s.text.strip())
    # Some embedded fonts carry no bold flag, only a weight in the name (pdf-raft).
    return bool(spans) and all(
        s.size >= body * 1.1 or s.flags & 16 or "bold" in s.font.lower() or "medi" in s.font.lower()
        for s in spans
    )


def split_headings(block: TextBlock, body: float) -> tuple[TextBlock, ...]:
    lines = block.lines
    if block.code or len(lines) < 2:
        return (block,)
    first = lines[0]
    if not re.fullmatch(r"\d+(?:\.\d+)*\.?", first.text) or not _strong(first, body):
        return (block,)
    title = lines[1]
    if abs(first.bbox[1] - title.bbox[1]) > body * 0.4 or not _strong(title, body):
        return (block,)
    if not re.search(r"[^\W\d_]{3,}", title.text) or len(title.text.split()) > 15:
        return (block,)
    # Headings and their first paragraph can be grouped into a single text block (pdf-raft).
    heading = TextBlock(
        bbox=(first.bbox[0], first.bbox[1], title.bbox[2], title.bbox[3]), lines=lines[:2]
    )
    rest = lines[2:]
    if not rest:
        return (heading,)
    bbox = (
        min(line.bbox[0] for line in rest),
        min(line.bbox[1] for line in rest),
        max(line.bbox[2] for line in rest),
        max(line.bbox[3] for line in rest),
    )
    return (heading, TextBlock(bbox=bbox, lines=rest))


def numbered_heading(block: TextBlock, body: float) -> bool:
    return (
        len(block.lines) == 2
        and re.fullmatch(r"\d+(?:\.\d+)*\.?", block.lines[0].text) is not None
        and abs(block.lines[0].bbox[1] - block.lines[1].bbox[1]) <= body * 0.4
        and all(_strong(line, body) for line in block.lines)
    )


def heading_level(block: TextBlock, body: float) -> int:
    # Only short text substantially larger than the body font is a heading.
    text = block.text
    if numbered_heading(block, body):
        return 2
    prose = re.search(r"[^\W\d_]{3,}", text) and not re.search(r"[=∑∫≤≥]", text)
    if not block.code and prose and len(text.split()) <= 25 and block.size >= body * 1.3:
        return 1 if block.size >= body * 1.7 else 2
    return 0


def clean_text(text: str) -> str:
    return " ".join(re.sub(r"(\w)-\n(?=[a-z])", r"\1", text).split())


def _row_pair(left: Line, right: Line, body: float) -> bool:
    return (
        abs(left.bbox[1] - right.bbox[1]) < body * 0.4
        and right.bbox[0] - left.bbox[2] >= body * 0.3
        and (right.bbox[0] - left.bbox[2] >= body or _strong(left, float("inf")))
        and len(left.text.split()) <= 3
        and bool(re.search(r"[A-Za-z]", left.text))
    )


def _split_row_lines(block: TextBlock, body: float) -> TextBlock:
    # A long bold field may share one extracted line with its value (pdf-raft).
    has_pair = any(
        _row_pair(block.lines[i], block.lines[i + 1], body) for i in range(len(block.lines) - 1)
    )
    if not has_pair:
        return block
    lines: list[Line] = []
    for line in block.lines:
        spans = line.spans
        split = next(
            (
                i
                for i in range(1, len(spans))
                if spans[i].text.strip()
                and _strong(Line(bbox=spans[0].bbox, spans=(spans[0],)), float("inf"))
                and not _strong(Line(bbox=spans[i].bbox, spans=(spans[i],)), float("inf"))
                and spans[i].bbox[0]
                - next(span.bbox[2] for span in reversed(spans[:i]) if span.text.strip())
                >= body * 0.3
            ),
            None,
        )
        if split is None:
            lines.append(line)
            continue
        for group in (spans[:split], spans[split:]):
            visible = tuple(span for span in group if span.text.strip())
            bbox = (visible[0].bbox[0], line.bbox[1], visible[-1].bbox[2], line.bbox[3])
            lines.append(Line(bbox=bbox, spans=group))
    return block.model_copy(update={"lines": tuple(lines)})


def combine_table_blocks(blocks: tuple[TextBlock, ...], body: float) -> tuple[TextBlock, ...]:
    blocks = tuple(_split_row_lines(block, body) for block in blocks)
    result: list[TextBlock] = []
    for block in blocks:
        if result:
            prior = result[-1]
            pairs = [
                i
                for i in range(len(prior.lines) - 1)
                if _row_pair(prior.lines[i], prior.lines[i + 1], body)
            ]
            if len(pairs) >= 2 and block.lines:
                right = prior.lines[pairs[0] + 1].bbox[0]
                # A wrapped value may start the next text block (pdf-raft).
                if (
                    abs(block.lines[0].bbox[0] - right) < body
                    and 0 <= block.bbox[1] - prior.bbox[3] <= body * 2
                    and any(
                        _row_pair(block.lines[i], block.lines[i + 1], body)
                        for i in range(len(block.lines) - 1)
                    )
                ):
                    bbox = (
                        min(prior.bbox[0], block.bbox[0]),
                        prior.bbox[1],
                        max(prior.bbox[2], block.bbox[2]),
                        block.bbox[3],
                    )
                    result[-1] = TextBlock(bbox=bbox, lines=prior.lines + block.lines)
                    continue
        result.append(block)
    return tuple(result)


def _table(lines: tuple[Line, ...], body: float) -> str | None:
    pairs = [i for i in range(len(lines) - 1) if _row_pair(lines[i], lines[i + 1], body)]
    if not pairs:
        return None
    # Repeated aligned field/description pairs distinguish a table from two-column prose.
    first = pairs[0]
    x_left, x_right = lines[first].bbox[0], lines[first + 1].bbox[0]
    pairs = [
        i
        for i in pairs
        if abs(lines[i].bbox[0] - x_left) < body and abs(lines[i + 1].bbox[0] - x_right) < body
    ]
    # A bold section label and bold key support a one-row field table.
    if len(pairs) < 2 and not (
        first == 1 and lines[0].text.endswith(":") and _strong(lines[0], float("inf"))
    ):
        return None
    # In parallel paragraphs a sentence can end on a hanging fragment in *both* columns.
    if any(
        not _strong(lines[i], float("inf"))
        and lines[i].text.endswith((".", "!", "?"))
        and lines[i + 1].text.endswith((".", "!", "?"))
        for i in pairs[1:]
    ):
        return None
    prefix = clean_text("\n".join(line.text for line in lines[:first]))
    rows: list[tuple[str, str]] = []
    for row, start in enumerate(pairs):
        end = pairs[row + 1] if row + 1 < len(pairs) else len(lines)
        continuation = lines[start + 2 : end]
        if any(abs(line.bbox[0] - x_right) >= body for line in continuation):
            return None
        description = clean_text(
            "\n".join([lines[start + 1].text, *(line.text for line in continuation)])
        )
        rows.append((lines[start].text, description))

    def escape(text: str) -> str:
        return text.replace("|", r"\|")

    table = "|  |  |\n| --- | --- |\n" + "\n".join(
        f"| {escape(key)} | {escape(value)} |" for key, value in rows
    )
    return f"{prefix}\n\n{table}" if prefix else table


def _list(lines: tuple[Line, ...], body: float) -> str | None:
    marker = re.compile(r"^(?:[•●▪]|\d+[.)])(?:\s+|$)")
    marked = [line for line in lines if marker.match(line.text)]
    if not marked:
        return None
    # Indentation separates nested items and a return to body prose (pdf-raft).
    base = min(line.bbox[0] for line in marked)
    parts: list[tuple[str, str]] = []
    last_marker_x = base
    previous: Line | None = None
    for line in lines:
        text = line.text
        if marker.match(text):
            indent = "   " * max(0, round((line.bbox[0] - base) / body))
            text = re.sub(r"^[•●▪]", "-", text)
            parts.append(("item", indent + text))
            last_marker_x = line.bbox[0]
        elif (
            not parts
            or (
                parts[-1][0] == "item"
                and previous is not None
                and line.bbox[1] - previous.bbox[1] > body * 0.4
                and line.bbox[0] <= last_marker_x + body * 0.25
                and parts[-1][1].strip() not in {"-", "•"}
                # Same-indent lines can wrap; spacing or a finished sentence signals new prose.
                and (
                    line.bbox[1] - previous.bbox[1] > body * 1.6
                    or (
                        re.search(r"[.!?][\"\u2019)]?$", parts[-1][1]) is not None
                        and text[:1].isupper()
                    )
                )
            )
        ):
            parts.append(("prose", text))
        else:
            kind, value = parts[-1]
            parts[-1] = (kind, value + "\n" + text)
        previous = line
    output = ""
    last_kind = ""
    for kind, value in parts:
        indent = value[: len(value) - len(value.lstrip())] if kind == "item" else ""
        separator = "\n" if kind == last_kind == "item" else "\n\n"
        output += (separator if output else "") + indent + clean_text(value)
        last_kind = kind
    return output


def structured_text(block: TextBlock, body: float) -> str:
    return _table(block.lines, body) or _list(block.lines, body) or clean_text(block.text)
