"""Read a few source structures that reach Markdown as adjacent text blocks."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from itertools import pairwise

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.engine.content import word_count
from hearth.text.match_text import compatible

_PDF_PAGE = re.compile(r"<!-- page \d+(?: \(OCR\))? -->")
_FORM_LABEL = re.compile(r"^[A-Z]{1,2}-\d+[A-Z]*\b")
_FEE_VALUE = re.compile(r"^(?:(?:Paper|Online) Filing:? +)?\$[\d,]+(?:\.\d+)?(?:[ .]|$)", re.I)
_PRICE = re.compile(r"^\$[\d,]+(?:\.\d+)?(?:\s*[-\u2013]\s*\$[\d,]+(?:\.\d+)?)?")
_ADDRESS = re.compile(r"^\d+ +\w")
_DATE = re.compile(
    r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), +"
    r"[A-Z][a-z]+ +\d{1,2}, +\d{4}\b"
)
_RELEASE_TITLE = re.compile(r"^(?=.*[A-Z])[A-Z\d .()/\u2013-]{15,100}$")
_FILING_HEADER = re.compile(r"(Form Number and Title)\s+(Filing Category)\s+(Fee\(s\)|Filing Fee)")
_FIELD_VALUE = re.compile(r"^[A-Za-z][A-Za-z /()-]{1,30}:\s*[-+\u2212$]?\d[^\n]{0,60}$")
_GENERAL_FEE = re.compile(r"^general filing\b.*\$[\d,]+", re.I)
_FEE_CONTINUATION = re.compile(r"[a-z][a-z ,]{0,30}")
_LETTERED_FEES = re.compile(r"(?:[a-z]\. \$[\d,]+(?:\.\d+)? ?){2,}")
_FEE_VARIANT = re.compile(r"^\| ([^|\n]+) \| ((?:Paper Filing: )?\$[^|\n]+) \|$")
_CONDITION_WORD = re.compile(r"[a-z]{4,}|\d+")
_CONDITION_COMMON = {"with", "your", "have", "form", "filing", "filed", "applicant"}


def _text(block: Block, parts: Sequence[str]) -> Block:
    text = "\n\n".join(parts)
    return replace(block, text=text, words=word_count(text), source=text)


def filing_header(text: str) -> tuple[str, ...]:
    """A PDF page can preserve the column labels as one plain text line."""
    match = _FILING_HEADER.fullmatch(text)
    return match.groups() if match else ()


def is_pdf_page(text: str) -> bool:
    return _PDF_PAGE.fullmatch(text) is not None


def is_fee_row(label: str, values: str) -> bool:
    return bool(_FORM_LABEL.match(label) and _FEE_VALUE.match(values))


def form_headings(block: Block, labels: Sequence[str]) -> Block:
    keys = {m[0] for label in labels if (m := _FORM_LABEL.match(label))}
    if not keys:
        return block
    # An inferred PDF heading can be left open across pages of unrelated forms.
    path = tuple(h for h in block.path if not (m := _FORM_LABEL.match(h.title)) or keys == {m[0]})
    return replace(block, path=path)


def _fee_variant(
    block: Block, label: str, marker: str, query: frozenset[str]
) -> tuple[str, Block, float] | None:
    match = _FORM_LABEL.match(compatible(label))
    if not match or match[0].lower() not in query:
        return None
    matches = []
    for line in block.text.splitlines():
        if row := _FEE_VARIANT.fullmatch(line):
            hits = (
                query.intersection(_CONDITION_WORD.findall(compatible(row[1]).lower()))
                - _CONDITION_COMMON
            )
            if len(hits) >= 3:
                matches.append((len(hits), line))
    if not matches:
        return None
    best = max(score for score, _ in matches)
    # Adjacent date exceptions can share their boundary. Keep close matches together.
    rows = [line for score, line in matches if score >= best - 1][:3]
    table = "\n".join(("| Filing Category | Fee |", "| --- | --- |", *rows))
    view = _text(form_headings(block, (label,)), (marker, label, table))
    return label, view, 6.0 + min(best, 8) / 2


def _forms(page: Sequence[Block], query: frozenset[str]) -> Iterator[tuple[str, Block, float]]:
    marker = header = form = ""
    for i, block in enumerate(page):
        if is_pdf_page(block.text):
            marker, header, form = block.text, "", ""
        if not marker:
            continue
        if labels := filing_header(block.text):
            header = "| " + " | ".join(labels) + " |\n| --- | --- | --- |"
        elif block.kind == "table":
            if _FEE_VALUE.match(page[i - 1].text) and (
                variant := _fee_variant(block, form, marker, query)
            ):
                yield variant
            lines = block.text.splitlines()
            # A form directory can use an in-table title ahead of its column names.
            use = next(
                (
                    line
                    for line in lines[:3]
                    if sum(c.isalpha() for c in line) >= 8
                    and re.search(r"\b(?:fee|charges?|filing)\b", line, re.I)
                ),
                "",
            )
            if use:
                header = "\n".join((use, lines[1]))
        elif (
            (m := _FORM_LABEL.match(block.text))
            and "\n" not in block.text
            and "(continued)" not in block.text[:30].lower()
        ):
            previous = page[i - 1]
            # Two unseparated form identifiers leave the following price ambiguous.
            if _FORM_LABEL.match(previous.text):
                continue
            values = _fee_lines(page, i)
            # A fee can be printed on the line above the form's name (uscis.gov G-1055:
            # "General filing Paper Filing: $715 plus additional fees,").
            condition = previous.text if previous.text.lower().startswith("general filing") else ""
            if any(_FEE_VALUE.match(v) for v in values) or (
                values and _GENERAL_FEE.match(condition)
            ):
                form = block.text
                # Include the original page marker so the selected lines remain locatable.
                yield (
                    block.text,
                    _text(
                        form_headings(block, (block.text,)),
                        tuple(filter(None, (marker, header, condition, block.text, *values))),
                    ),
                    4.0 + 0.01 * len(m[0]),
                )


def _fee_lines(page: Sequence[Block], i: int) -> list[str]:
    """The lines after a form's name that belong to its fees, up to the next form.

    A PDF row can wrap: "if applicable" ends the paper fee above the name, the online fee
    follows, then the form's additional fees and their lettered amounts.
    """
    label = page[i]
    values: list[str] = []
    for item in page[i + 1 : i + 9]:
        text = item.text
        additional = bool(values) and values[-1] == "Additional Fees:"
        if (
            item.path != label.path
            or item.kind != "prose"
            or _FORM_LABEL.match(text)
            or text.lower().startswith("general filing")
            or not (
                _FEE_VALUE.match(text)
                or _FEE_CONTINUATION.fullmatch(text)
                or _LETTERED_FEES.fullmatch(text)
                or text == "Additional Fees:"
                or (additional and is_list_item(text) and "fee" in text.lower())
            )
        ):
            break
        values.append(text)
    # A trailing continuation or label with nothing after it belongs to no fee.
    while values and not (_FEE_VALUE.match(values[-1]) or _LETTERED_FEES.fullmatch(values[-1])):
        if values[-1] == "if applicable" and len(values) > 1 and _FEE_VALUE.match(values[-2]):
            break
        values.pop()
    return values


def _fields(page: Sequence[Block]) -> Iterator[tuple[str, Block, float]]:
    """A repeated title followed by named measurements is a record, even without pipes."""
    found = []
    for i, block in enumerate(page):
        label = block.text.rstrip(":")
        if (
            not block.path
            or block.kind != "prose"
            or not 2 <= block.words <= 10
            or not label[:1].isalpha()
            or "\n" in label
            or label.endswith((".", "?", "!"))
            or _FIELD_VALUE.fullmatch(label)
        ):
            continue
        values = []
        for item in page[i + 1 : i + 4]:
            if item.path != block.path or item.kind != "prose" or not item.text:
                break
            if not all(_FIELD_VALUE.fullmatch(line) for line in item.text.splitlines()):
                break
            values.append(item.text)
        if values:
            found.append((label, _text(block, (block.text, *values)), 0.0))
    if len(found) >= 2:
        yield from found


def _cards(page: Sequence[Block]) -> Iterator[tuple[str, Block, float]]:
    found = []
    for before, after in pairwise(page):
        if not before.path or not after.path or before.path[:-1] != after.path[:-1]:
            continue
        if (
            before.path != after.path
            and before.kind == after.kind == "prose"
            and _PRICE.match(before.text)
            and _ADDRESS.match(after.text)
            and not is_list_item(after.text)
            and "\n" not in before.text
            and "\n" not in after.text
            and len(before.text) + len(after.text) < 240
        ):
            found.append((before, after))
    # A recurring price/heading/address layout establishes which side owns the price.
    if len(found) < 3:
        return
    for before, after in found:
        h = after.path[-1]
        display = _text(replace(before, path=()), (before.text, h.line, after.text))
        yield h.title, display, 1.0


def _release_paragraph(text: str, subject: frozenset[str]) -> str:
    def support(paragraph: str) -> int:
        words = set(re.findall(r"\w+", compatible(paragraph).lower()))
        return len(subject & words) if len(paragraph) <= 550 else 0

    paragraphs = (" ".join(part.split()) for part in re.split(r"\n\s*\n", text.strip()))
    best = max(paragraphs, key=support, default="")
    return best if support(best) >= 2 else ""


def _releases(page: Sequence[Block], query: frozenset[str]) -> Iterator[tuple[str, Block, float]]:
    for block in page:
        if block.kind != "code" or not block.text.startswith("```\n"):
            continue
        lines = block.text.splitlines()
        release = next((m[0] for line in lines[1:8] if (m := _DATE.search(line))), "")
        title_index = next(
            (i for i, line in enumerate(lines[8:30], 8) if _RELEASE_TITLE.fullmatch(line.strip())),
            0,
        )
        if not release or not title_index:
            continue
        title = lines[title_index].strip()
        subject = query.difference(re.findall(r"\w+", compatible(title).lower()))
        paragraph = _release_paragraph("\n".join(lines[title_index + 1 :]), subject)
        if not paragraph or (
            not query.intersection({"release", "released", "embargoed"})
            and not re.search(r"\b\d", paragraph)
        ):
            continue
        # An untagged preformatted release can hold both the dated heading and the lead.
        # Keep their authored order, reflowing the lead's fixed-width line breaks.
        starts = " ".join(line.strip() for line in lines[1:8] if release in line)
        yield paragraph, _text(block, (starts, title, paragraph)), 9.0


def structured_prose(
    page: Sequence[Block], query: frozenset[str]
) -> Iterator[tuple[str, Block, float]]:
    yield from _forms(page, query)
    yield from _fields(page)
    if query & {"rent", "price", "address", "bedroom"}:
        yield from _cards(page)
    yield from _releases(page, query)
