"""A citation identifies the reading in which to look for the subject of a question."""

import re
from itertools import groupby

from hearth.output.sections import strip_links

_FIELD = re.compile(r"^\*\*([^*\n]{1,60}?)\s*:\*\*[^\S\n]*\n\s*([^\n]+)$", re.M)
_CUE = re.compile(r"\b(?:according to|under|in|per)\s|[:(]", re.I)


def passage_question(question: str, markdown: str, title: str = "") -> str:
    """Only remove a source qualifier that identifies this document itself."""
    if not markdown or not _CUE.search(question):
        return question
    # Both readers see the front matter. A work mentioned later in the body can
    # be a different source. Its name must stay in the question.
    front = re.split(r"^#{1,6}\s", markdown[:4096], maxsplit=1, flags=re.M)[0]
    fields = [
        (label.strip().casefold(), strip_links(value).strip().casefold())
        for label, value in _FIELD.findall(front)
    ]
    ids = [f"{label} {value}" for label, value in fields]
    # A colon can introduce a review of the cited work. Only a complete document
    # title (apart from a site suffix) or a printed identifier establishes the match.
    titles = [
        name
        for name in (title.casefold(), title.partition(" | ")[0].casefold())
        if not any(name.startswith(label + " ") for label, _ in fields)
    ]
    query = question.strip().rstrip("?!.").strip()
    folded = query.casefold()
    names = sorted(
        dict.fromkeys(name for name in (*ids, *titles) if name and name in folded),
        key=len,
        reverse=True,
    )
    for _, same_length in groupby(names, key=len):
        literal = "(?:" + "|".join(map(re.escape, same_length)) + ")"
        # For equally specific identifiers, an explicit introduction identifies the
        # citation even if the subject at the end is also printed in the front matter.
        if start := re.match(rf"(?:according to {literal},\s*|{literal}:\s+)", query, re.I):
            return query[start.end() :].strip() or question
        suffix = rf"(?:\s+(?:according to|in|under|per)\s+{literal}|\s*\({literal}\))"
        if end := re.search(suffix + "$", query, re.I):
            return query[: end.start()].strip() or question
    return question
