"""Match a numbered heading by its complete section number and title."""

import re

from hearth.answers.passages.blocks import Block, Heading
from hearth.answers.passages.entries import headed_ranges
from hearth.answers.passages.literal import text_read
from hearth.answers.passages.ranking import lexical_matcher

_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)+(?!\w|\.\d)")
_HEADING = re.compile(r"(\d+(?:\.\d+)+)[.)]?\s*([^\W\d_].*)")


def numbered_heading(page: tuple[Block, ...], query: str) -> Heading | None:
    numbers = set(_NUMBER.findall(query))
    if not numbers:
        return None
    query = text_read(query).casefold()
    matches = []
    for heading, span in headed_ranges(page).items():
        if span == (0, len(page)):
            continue
        named = _HEADING.fullmatch(text_read(heading.title).casefold())
        if not named or named[1] not in numbers:
            continue
        number, title = named.groups()
        # A number also occurs in cross-references, and titles repeat in large
        # manuals. Together they locate a section, including its child headings.
        if re.search(rf"(?<![\w.]){re.escape(number)}[.)]?\s*{re.escape(title)}(?!\w)", query):
            matches.append(heading)
    return matches[0] if len(matches) == 1 else None


# A changelog often dates a release in the same heading. Its complete version identifies
# the subtree even when every release discusses the same feature.
_RELEASE = re.compile(
    r"(?:version\s+)?v?(\d+\.\d+\.\d+(?:-[\w.-]+)?)(?:\s+\(?\d{4}-\d\d-\d\d\)?)?\s*¶?", re.I
)
_RELEASE_QUERY = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:-[\w.-]+)?)(?![\w.]|[-+])", re.I)


def release_span(page: tuple[Block, ...], query: str) -> tuple[int, int] | None:
    # A leading version scopes a release. Elsewhere it can name the release that
    # introduced a regression whose fix belongs to a later entry.
    if not _RELEASE_QUERY.match(query.strip()):
        return None
    versions = set(_RELEASE_QUERY.findall(query))
    if len(versions) != 1:
        return None
    spans = [
        span
        for h, span in headed_ranges(page).items()
        if (m := _RELEASE.fullmatch(text_read(h.title))) and m[1] in versions
    ]
    return spans[0] if len(spans) == 1 else None


def scoped_release(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    leading = _RELEASE_QUERY.match(query.strip())
    if not leading or (span := release_span(page, query)) is None:
        return page
    topic = re.sub(r"\b(?:version|release)\b", " ", query.strip()[leading.end() :], flags=re.I)
    match = lexical_matcher(topic)
    terms = match(topic).terms
    start, end = span
    group = page[start:end]
    return group if terms and any(terms <= match(b.text).terms for b in group) else page
