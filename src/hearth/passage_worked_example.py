"""Pair a requested worked example with the author's explanation in the same section."""

import re
from collections.abc import Sequence

from hearth.passage_blocks import Block, assemble
from hearth.passage_ranking import Candidate, _matcher

_REASON = re.compile(r"\b(?:because|reason|why)\b|^(?:note that|however)\b", re.I)
_LABEL = re.compile(r"\b(?:listing|example|figure)\s+\d+(?:[.-]\d+)*\b", re.I)


def explained_example(
    page: tuple[Block, ...], ranked: Sequence[Candidate], query: str, limit: int
) -> tuple[Block, ...]:
    if not re.search(r"\bwhy\b", query, re.I) or not re.search(r"\bhow\b", query, re.I):
        return ()
    for candidate in ranked[:5]:
        start, end = candidate.unit.indices[0], candidate.unit.indices[-1]
        first = page[start]
        if (
            first.kind != "prose"
            or not first.path
            or first.path != page[ranked[0].unit.indices[0]].path
        ):
            continue
        indices = list(candidate.unit.indices)
        if page[end].kind != "code":
            # A reference to a numbered listing can introduce its file name and code.
            label = _LABEL.search(first.text)
            if not label:
                continue
            end = next(
                (i for i in range(start + 1, min(len(page), start + 4)) if page[i].kind == "code"),
                -1,
            )
            if end < 0 or not any(
                label[0].casefold() in b.text.casefold() for b in page[end + 1 : end + 3]
            ):
                continue
            indices = list(range(start, end + 1))
        elif not first.text.rstrip().endswith(":"):
            continue
        if not all(page[i].path == first.path for i in indices):
            continue
        notes = [
            j
            for j in range(max(0, start - 10), min(len(page), end + 4))
            if page[j].path == first.path
            and page[j].kind == "prose"
            and _REASON.search(page[j].text)
            and j not in indices
        ]
        if not notes:
            continue
        reason_query = re.split(r"\bwhy\b", query, maxsplit=1, flags=re.I)[1]
        reason_words = _matcher(
            re.split(r",? and how\b", reason_query, flags=re.I)[0], focused=True
        )
        reason = max(
            notes,
            key=lambda j: (
                len(reason_words(page[j].text).terms),
                bool(re.search(r"\bwhy\s*:", page[j].text, re.I)),
                -abs(start - j),
            ),
        )
        result = tuple(page[i] for i in sorted((*indices, reason)))
        if len(assemble(result)[0]) <= limit:
            return result
    return ()
