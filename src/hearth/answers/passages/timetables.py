"""Keep the adjacent cells of a timetable row flattened by the PDF reader."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import replace

from hearth.answers.passages.blocks import Block, Heading, assemble
from hearth.answers.passages.forms import is_pdf_page
from hearth.answers.passages.labelled import _record
from hearth.engine.content import word_count
from hearth.text.match_text import compatible

_CLOCK = re.compile(r"\d{1,2}:\d{2}(?:\s*[ap]m?)?", re.I)
_STOP = re.compile(r"([^\n(]+)\s+\(([A-Z0-9]{2,5})\)")
_WORD = re.compile(r"[^\W_]+")
_SERVICE = re.compile(r"\d{1,6}[a-z]?", re.I)
_NAMED_SERVICE = re.compile(r"\b(?:service(?: number)?|train) (\d{1,6}[a-z]?)\b")


def _station_rows(page: Sequence[Block]) -> Iterator[tuple[tuple[str, ...], str, str, Block]]:
    marker = None
    service: tuple[Block, ...] = ()
    route: tuple[Heading, ...] = ()
    for i in range(1, len(page) - 1):
        block = page[i]
        if is_pdf_page(page[i - 1].text):
            marker, service, route = page[i - 1], (), ()
        if not marker:
            continue
        left, right = page[i - 1], page[i + 1]
        if route and block.path != route:
            service, route = (), ()
        if block.text.casefold() == "service number" and (
            left.path == block.path == right.path
            and _SERVICE.fullmatch(left.text)
            and _SERVICE.fullmatch(right.text)
        ):
            service = (left, block, right)
        if not service or not (station := _STOP.fullmatch(block.text)):
            continue
        if (
            not block.path
            or left.path != block.path
            or right.path != block.path
            or not (_CLOCK.fullmatch(left.text) and _CLOCK.fullmatch(right.text))
        ):
            continue
        # These are adjacent source cells. Preserve their order and service labels.
        # The PDF text does not retain enough alignment to assign a direction here.
        route = block.path
        record = _record(left, (left, block, right))
        context = [marker.text, *(h.line for h in service[0].path), *(b.text for b in service)]
        headings = (*service[0].path, *(h for h in block.path if h not in service[0].path))
        labels = (service[0].text, service[-1].text, *(h.title for h in headings))
        header = "\n\n".join(context)
        heading = Heading(-1 - marker.start, 7, "", header, marker.word_start, word_count(header))
        path = (heading, *(h for h in block.path if h not in service[0].path))
        name = station[1].split(",", 1)[0].strip()
        yield labels, name, station[2], replace(record, path=path)


def timetable(page: Sequence[Block], phrase: str, limit: int) -> tuple[Block, ...]:
    if not any(word in phrase for word in (" time ", " departure ", " arrival ", " timetable ")):
        return ()
    groups: dict[tuple[str, ...], list[tuple[str, Block]]] = defaultdict(list)
    counts: dict[tuple[str, ...], int] = defaultdict(int)
    for scope, name, code, row in _station_rows(page):
        counts[scope] += 1
        key = " ".join(_WORD.findall(compatible(name).casefold()))
        if f" {key} " in phrase or f" {compatible(code).casefold()} " in phrase:
            groups[scope].append((key, row))
    # Prefer a service that contains both named stops, even across printed pages.
    # If the caller specified a service number, its rows take precedence.
    requested = frozenset(_NAMED_SERVICE.findall(phrase))
    eligible = (
        (scope, rows)
        for scope, rows in groups.items()
        if counts[scope] >= 2 and (not requested or requested.intersection(scope[:2]))
    )
    _, best = max(
        eligible,
        key=lambda item: (
            len({name for name, _ in item[1]}),
            sum(
                f" {' '.join(_WORD.findall(compatible(title).casefold()))} " in phrase
                for title in item[0][2:]
            ),
        ),
        default=((), []),
    )
    visible: list[Block] = []
    names: set[str] = set()
    for name, row in best:
        if name in names:
            continue
        if len(assemble((*visible, row))[0]) <= limit:
            names.add(name)
            visible.append(row)
    return tuple(visible)
