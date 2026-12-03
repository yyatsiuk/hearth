"""Explicit signs in the public reading that fields or part of a section are withheld."""

import re

from hearth.answers.passages.table_headers import cells
from hearth.output.abstract_preview import abstract_warnings
from hearth.output.sections import fence_after_line, sections, strip_links
from hearth.output.warning_text import INCOMPLETE

_PLACEHOLDER = re.compile(r"obfuscat(?:ion|ed)", re.I)
_FIELD = re.compile(
    r"\b(?:amount|balance|count|date|employees|founded|funding|number|price|raised|"
    r"revenue|salary|total|valuation|value)\b",
    re.I,
)
_LOGIN = r"(?:join|sign in|sign up|log in)"
_ACCESS = re.compile(rf"\b(?:{_LOGIN} to (?:view|see|read)|request access)\b", re.I)
_REPLACES = re.compile(rf"{_LOGIN} to (?:view|see|read) (?P<what>[\w \u2019'-]{{1,75}})[.!]?", re.I)
_LIMITS = re.compile(
    r"to (?:view|see|read) [\w \u2019'-]{0,65}\b(?:complete|full) (?P<what>[\w \u2019'-]{1,65}), "
    rf"(?:request access|{_LOGIN})[. »→]*",
    re.I,
)


def _placeholder_fields(markdown: str) -> bool:
    if not _PLACEHOLDER.search(markdown):
        return False
    labels: set[str] = set()
    section_values: int | None = None
    previous = ""
    fence = None
    for raw in markdown.splitlines():
        was_fenced = fence is not None
        fence = fence_after_line(fence, raw)
        if was_fenced or fence is not None:
            previous = ""
            continue
        line = raw.strip()
        if not line:
            continue
        if heading := re.match(r"^#{1,6} (.+)", line):
            section_values = 0 if _FIELD.search(heading[1]) else None
        # A value may be the next paragraph, or a cell beside its row label.
        label = previous
        value = line
        if line.startswith("|"):
            row = cells(line)
            if len(row) == 2:
                label, value = row
        label = label.strip("*# :")
        if _PLACEHOLDER.fullmatch(value.strip("*")):
            if section_values is not None:
                # The heading can label an entire column or group of repeated records.
                section_values += 1
                if section_values >= 2:
                    return True
            if re.fullmatch(r"[\w -]{1,60}", label) and _FIELD.search(label):
                labels.add(label.casefold())
                if len(labels) > 1:
                    return True
        previous = line
    return False


def _section_gate(markdown: str) -> bool:
    if not _ACCESS.search(markdown):
        return False
    headings = sections(markdown)
    for index, section in enumerate(headings):
        end = headings[index + 1].start if index + 1 < len(headings) else len(markdown)
        body = markdown[section.start : end].partition("\n")[2].strip()
        last = body.rsplit("\n", 1)[-1]
        if not _ACCESS.search(last):
            continue
        prompt = strip_links(last).strip("* ")
        # A generic join link beside public text says nothing about what is missing.
        if limit := _LIMITS.fullmatch(prompt):
            # An access link for another resource does not limit the section just read.
            subject = limit["what"].casefold().removesuffix(" history")
            heading = " ".join(re.findall(r"\w+", section.title.casefold().replace("&", " and ")))
            if f" {subject} " in f" {heading} ":
                return True
        if (match := _REPLACES.fullmatch(prompt)) and body == last:
            # The object must name this section. A link to view another profile or an
            # account page in an otherwise empty section proves no omission here.
            target = re.sub(r"^(?:the |your |full |complete )+", "", match["what"].casefold())
            if target == section.title.casefold() or target == "this section":
                return True
    return False


def access_warnings(markdown: str) -> tuple[str, ...]:
    notes = abstract_warnings(markdown)
    if _section_gate(markdown):
        return (
            *notes,
            INCOMPLETE + "section content withheld: the page asks for access to view it.",
        )
    if _placeholder_fields(markdown):
        return (
            *notes,
            INCOMPLETE + "field values withheld: multiple values are printed as placeholders.",
        )
    return notes
