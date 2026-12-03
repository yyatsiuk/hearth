"""OpenAlex's own index records for a plain question about papers, citations or an author.

docs/DESIGN.md section 10, Publisher records named by the question.
On 2026-11-26 a tester wrote OpenAlex
addresses by hand for "papers citing X", "most cited on a topic since a year" and an
author's h-index, and counts from aggregators differed up to twofold. Each question below
has one OpenAlex address (`engine/adapters/research_urls.py` reads it). A question naming
another index (Google Scholar, Semantic Scholar, Scopus) asks for that index's number,
which OpenAlex does not have, so it gets nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from urllib.parse import urlencode

from hearth.answers.records.publisher_record import Record

OA = "https://api.openalex.org/"
_OTHER_INDEX = re.compile(
    r"google scholar|semantic scholar|\bscopus\b|web of science|researchgate|\bpubmed\b", re.I
)
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+)")
_H_INDEX = re.compile(r"\bh[- ]?index\b|\bi10[- ]?index\b", re.I)
_CITATIONS = re.compile(
    r"\bcitations?\b|\bcited\b|\bcitation count\b|\bworks count\b"
    r"|\bhow many (?:papers|publications)\b",
    re.I,
)
_MOST = re.compile(r"\b(?:most|highly|top)[- ]cited\b|\bmost citations\b", re.I)
_WORKS = r"(?:papers?|works?|articles?|publications?|studies|research)"
_TOPIC = re.compile(
    _WORKS + r"\s+(?:on|about|regarding|covering|related to)\s+(?P<topic>.+?)"
    r"(?=\s+(?:since|after|from|published|appeared|released|that|which|were|are|between"
    r"|during|over\s+the|in\s+(?:19|20)\d\d)\b"
    r"|\s+(?:in\s+the\s+)?(?:last|past)\s+\d|[?!;]|\.(?:\s|$)|$)",
    re.I,
)
_CITING = re.compile(
    r"\b(?:" + _WORKS + r"|who)\b[^?]{0,30}?\b(?:cite|cites|citing|cited|reference|references"
    r"|referencing)\s+(?!by\b)(?P<title>.+)",
    re.I,
)
_QUOTED = re.compile(r"[\"\u201c\u2018']([^\"\u201d\u2019']{8,300})[\"\u201d\u2019']")
_COUNT = (
    re.compile(r"\bcitation count (?:of|for)\s+(?:the\s+(?:paper|article)\s+)?(?P<t>.+)", re.I),
    re.compile(
        r"\bhow many (?:citations|times)\b.*?\b(?:does|did|has|have|is)\s+"
        r"(?:the\s+(?:paper|article)\s+)?(?P<t>.+?)"
        r"\s+(?:have|got|get|received?|been cited|accumulated)\b",
        re.I,
    ),
)
_TAIL = re.compile(
    r"(?:\s+(?:the\s+)?most(?:\s+often)?|\s+(?:since|after|in)\s+(?:19|20)\d\d|\s+on openalex"
    r"|\s+according to openalex)?\s*[?.!]*\s*$",
    re.I,
)
# Capitalised words of a person's name, with particles and initials: "Fei-Fei Li".
_NAME = re.compile(
    r"(?<![\w-])((?:(?:[A-Z]['\u2019])?[A-Z][a-z\u00e0-\u00ff]+(?:-[A-Z]?[a-z]+)?|[A-Z]\.)"
    r"(?:\s+(?:(?:de|van|von|der|da|di|le|la|du)\s+)?(?:(?:[A-Z]['\u2019])?[A-Z][a-z\u00e0-\u00ff]+"
    r"(?:-[A-Z]?[a-z]+)?|[A-Z][a-z]*[A-Z][a-z]+|[A-Z]\.)){1,3})(?:['\u2019]s)?(?![\w-])"
)
_NOT_NAMES = frozenset(
    [
        "what",
        "which",
        "who",
        "how",
        "is",
        "are",
        "the",
        "in",
        "on",
        "of",
        "for",
        "according",
        "openalex",
        "total",
        "overall",
        "lifetime",
        "career",
        "citations",
        "citation",
        "index",
        "h-index",
        "and",
        "number",
        "does",
        "did",
        "has",
        "have",
        "give",
        "list",
        "show",
        "find",
        "tell",
        "me",
        "current",
        "latest",
    ]
)
# Two titles in one citation question: "X versus Y", "X or Y", "X compared with Y".
_JOINS = r"\s+(?:versus|vs\.?|or|and|compared (?:with|to))\s+"
# Words of paper titles that are nobody's name ("Deep Residual Learning").
_TITLE_WORDS = frozenset(
    """
    learning deep neural network networks model models attention recognition language image
    images transformer transformers generation retrieval reasoning residual vision large
    survey analysis data training system systems approach method methods towards toward
    using via graph diffusion representation representations convolutional generative
    """.split()  # noqa: SIM905 - a word list reads best as words
)
_PAPERISH = re.compile(r"\b(?:paper|article|study|titled|preprint)\b|[\"\u201c]", re.I)


def papers(question: str, today: date) -> tuple[Record, ...]:
    """OpenAlex's own records for authors' metrics, papers' citations, the works citing a
    paper, the most cited works on a topic, or a DOI; nothing for any other question."""
    if _OTHER_INDEX.search(question):
        return ()
    if record := _identified(question) or _listed(question, today):
        return (record,)
    return _counted_records(question)


def _identified(question: str) -> Record | None:
    if doi := _DOI.search(question):
        return _doi(doi[1].rstrip(".,;:)]?"), crossref="crossref" in question.casefold())
    return None


def _listed(question: str, today: date) -> Record | None:
    if _MOST.search(question) and (topic := _TOPIC.search(question)):
        return _most_cited(_clean(topic["topic"]), _since(question, today))
    if (citing := _CITING.search(question)) and (title := _title(citing["title"], question)):
        return _paper(title, follow=_citing(title))
    return None


def _counted_records(question: str) -> tuple[Record, ...]:
    """Authors for an h-index; otherwise the titles a citation question names, then authors.

    "citation count of Attention Is All You Need versus Deep Residual Learning for Image
    Recognition" named an author record for "Deep Residual Learning" (research run,
    2026-11-26): titles joined by versus, or or and are papers, never people.
    """
    authors = tuple(_author(name) for name in _people(question))
    if _H_INDEX.search(question):
        return authors
    if not _CITATIONS.search(question):
        return ()
    if titles := _counted(question):
        return tuple(_paper(title) for title in titles)
    return authors if not _PAPERISH.search(question) else ()


def _clean(text: str) -> str:
    # The filter syntax separates filters with commas and values with colons and bars.
    return " ".join(re.sub(r"[,:|\"\u201c\u201d]", " ", text).split()).strip(" ?.")


def _since(question: str, today: date) -> tuple[str, str]:
    if m := re.search(r"\b(?:since|from|starting(?:\s+in)?)\s+((?:19|20)\d\d)\b", question, re.I):
        return f"{m[1]}-01-01", ""
    if m := re.search(r"\bafter\s+((?:19|20)\d\d)\b", question, re.I):
        return f"{int(m[1]) + 1}-01-01", ""
    if m := re.search(r"\b(?:last|past)\s+(\d{1,2})\s+years?\b", question, re.I):
        return f"{today.year - int(m[1])}-01-01", ""
    if m := re.search(r"\b(?:in|during)\s+((?:19|20)\d\d)\b", question, re.I):
        return f"{m[1]}-01-01", f"{m[1]}-12-31"
    return "", ""


def _most_cited(topic: str, window: tuple[str, str]) -> Record:
    start, end = window
    filters = [f"title_and_abstract.search:{topic}"]
    filters += [f"from_publication_date:{start}"] if start else []
    filters += [f"to_publication_date:{end}"] if end else []
    query = {"filter": ",".join(filters), "sort": "cited_by_count:desc", "per-page": "8"}
    span = f" · {start[:4]}" + (" only" if end else " onward") if start else ""
    return Record(
        OA + "works?" + urlencode(query),
        f"OpenAlex's own list of the most cited works · {topic}{span}",
    )


def _title(text: str, question: str) -> str | None:
    if quoted := _QUOTED.search(question):
        return _clean(quoted[1])
    title = _clean(_TAIL.sub("", text.strip()))
    # A title, not a word or a name: "papers citing BERT" would list papers titled BERT.
    return title if len(title.split()) >= 3 and _person(title) != title else None


def _counted(question: str) -> tuple[str, ...]:
    quoted = [_clean(q) for q in _QUOTED.findall(question)]
    if quoted:
        return tuple(dict.fromkeys(quoted))[:3]
    for pattern in _COUNT:
        if match := pattern.search(question):
            parts = re.split(_JOINS, match["t"], flags=re.I)
            titles = [t for part in parts if (t := _title(part, ""))]
            return tuple(dict.fromkeys(titles))[:3]
    return ()


def _paper(title: str, follow: Callable[[str], Record | None] | None = None) -> Record:
    query = {"filter": f"title.search:{title}", "sort": "cited_by_count:desc", "per-page": "5"}
    return Record(
        OA + "works?" + urlencode(query), f"OpenAlex's own record of the paper · {title}", follow
    )


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


_WORK = re.compile(r"\[([^\]]+)\]\((https://openalex\.org/W\d+)\)")


def _citing(title: str) -> Callable[[str], Record | None]:
    """From the paper's own record, the list of works citing it, most cited first."""

    def follow(reading: str) -> Record | None:
        works = [(m, line) for line in reading.splitlines() if (m := _WORK.search(line))]
        if not works:
            return None
        first, _ = works[0]
        found = _norm(first[1])
        # Only the paper asked for: a near title is another paper and another list.
        if found != _norm(title) and not found.startswith(_norm(title) + " "):
            return None
        # A preprint and its publication, on one line or two (ReAct's two records have
        # different first-author ids, 2026-11-26): works citing either.
        ids = [
            work
            for match, line in works
            if _norm(match[1]) == found
            for work in re.findall(r"\(https://openalex\.org/(W\d+)\)", line)
        ]
        query = {
            "filter": "cites:" + "|".join(dict.fromkeys(ids)),
            "sort": "cited_by_count:desc",
            "per-page": "8",
        }
        return Record(
            OA + "works?" + urlencode(query),
            f"OpenAlex's own list of works citing it, most cited first · {first[1]}",
        )

    return follow


def _person(text: str) -> str | None:
    found = _people(text)
    return found[0] if found else None


def _people(text: str) -> tuple[str, ...]:
    """Every run of capitalised words shaped like a person's name, at most three."""
    names: list[str] = []
    for match in _NAME.finditer(text):
        words = match[1].split()
        while words and words[0].casefold() in _NOT_NAMES:
            words = words[1:]
        if (
            2 <= len(words) <= 4
            and not any(w.casefold() in _NOT_NAMES for w in words)
            and not any(w.casefold() in _TITLE_WORDS for w in words)
        ):
            names.append(" ".join(words))
    return tuple(dict.fromkeys(names))[:3]


def _author(name: str) -> Record:
    query = {"search": name, "sort": "cited_by_count:desc", "per-page": "3"}
    return Record(OA + "authors?" + urlencode(query), f"OpenAlex's own author record · {name}")


def _doi(doi: str, *, crossref: bool) -> Record:
    if crossref:
        return Record(
            f"https://api.crossref.org/works/{doi}", f"Crossref's own record of the work · {doi}"
        )
    return Record(f"https://doi.org/{doi}", f"OpenAlex's own record of the work · DOI {doi}")
