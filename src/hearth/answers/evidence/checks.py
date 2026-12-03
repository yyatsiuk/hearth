"""A record the call named from the question is listed only when its reading is what was asked.

docs/DESIGN.md section 10, Publisher records named by the question. Two wrong records were
listed as the primary source on 2026-11-26: a levonorgestrel label for the "drug" "and", and
"OpenAlex's own author record · Deep Residual Learning" saying "No matching authors.". A
record fetched by a name is now checked against its reading: a label's generic or brand name
is the drug asked for, an author's name holds the asked name's words, a paper's title is the
asked title, a trial is the asked number, a work is the asked DOI. A record that does not
match, or a list that came back empty where an empty list answers nothing, is dropped and the
reply is built from the other sources. An empty shortage, recall or earthquake list is an
answer and stays.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence

from hearth.answers.evidence.official import PRIMARY_MARK
from hearth.answers.records.fda import LABEL_TITLE
from hearth.answers.records.places import STATES
from hearth.answers.records.publisher_records import style
from hearth.answers.records.releases import repository_follow
from hearth.models import Document, SearchResponse

_LINK = re.compile(r"\[([^\]]+)\]\(https://openalex\.org/([WA])\d+\)")


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", plain.casefold())


def _first(markdown: str, kind: str) -> str | None:
    return next((m[1] for m in _LINK.finditer(markdown) if m[2] == kind), None)


def _label(asked: str, markdown: str) -> bool:
    head = "\n".join(markdown.split("\n\n")[:3])
    generic = re.search(r"Generic name: ([^·\n]+)", head)
    brand = re.search(r"Brand name: ([^·\n]+)", head)
    names: set[str] = set()
    for found in (generic, brand):
        for name in re.split(r",\s*|\s+and\s+|;\s*", found[1] if found else ""):
            if words := _words(name):
                names.update({" ".join(words), words[0]})
    return any(" ".join(_words(a)) in names for a in re.split(r"[()]", asked) if a.strip())


def _author(asked: str, markdown: str) -> bool:
    name = _first(markdown, "A")
    return name is not None and set(_words(asked)) <= set(_words(name))


def _title(asked: str, markdown: str) -> bool:
    found = _first(markdown, "W")
    if found is None:
        return False
    title, want = " ".join(_words(found)), " ".join(_words(asked))
    return title == want or title.startswith(want + " ")


def _number(asked: str, markdown: str) -> bool:
    return f"study {asked}" in markdown


def _doi(asked: str, markdown: str) -> bool:
    return asked.removeprefix("DOI ").casefold() in markdown.casefold()


def _listed(_asked: str, markdown: str) -> bool:
    return "No matching works." not in markdown


def _state(asked: str, markdown: str) -> bool:
    name = next((n for n, code in STATES.items() if code == asked), "")
    return bool(name) and f"{name} average gas prices" in markdown.casefold()


def _states_listed(asked: str, markdown: str) -> bool:
    names = [n for n, code in STATES.items() if code in asked.split(", ")]
    return bool(names) and all(f"## {n.title()}" in markdown for n in names)


def _forms(asked: str, markdown: str) -> bool:
    return all(form in markdown for form in asked.split(", "))


def _repository(asked: str, markdown: str) -> bool:
    return repository_follow(asked)(markdown) is not None


# Which check a named record gets, by its address and title; the first that applies.
_CHECKS: tuple[tuple[str, str, Callable[[str, str], bool]], ...] = (
    ("https://api.fda.gov/drug/label.json", LABEL_TITLE, _label),
    ("https://api.openalex.org/authors", "OpenAlex's own author record", _author),
    ("https://api.openalex.org/works", "OpenAlex's own record of the paper", _title),
    ("https://api.openalex.org/works", "OpenAlex's own list", _listed),
    ("https://clinicaltrials.gov/study/", "ClinicalTrials.gov's own record", _number),
    ("https://doi.org/", "OpenAlex's own record of the work", _doi),
    ("https://gasprices.aaa.com/", "AAA's own", _state),
    ("https://www.dol.gov/agencies/whd/", "Department of Labor's own", _states_listed),
    ("https://www.uscis.gov/sites/default/files/", "USCIS's own", _forms),
    ("https://api.github.com/search/", "GitHub's own repository search", _repository),
)


def matches(url: str, title: str, document: Document) -> bool:
    """Whether a listing's reading is the record its title says was asked for."""
    name = title.removeprefix(PRIMARY_MARK)
    if name == title or not document.ok or style(url, name) is None:
        return True  # not a named record, or unread: the reading receipt says why
    asked = name.rpartition(" · ")[2]
    return all(
        check(asked, document.markdown)
        for address, opening, check in _CHECKS
        if url.startswith(address) and name.startswith(opening)
    )


def drop_unmatched(
    response: SearchResponse, documents: Sequence[Document]
) -> tuple[SearchResponse, tuple[Document, ...]]:
    """The listings and readings less the named records that are not what was asked."""
    wrong = {
        i
        for i, (result, document) in enumerate(zip(response.results, documents, strict=False))
        if not matches(result.url, result.title, document)
    }
    if not wrong:
        return response, tuple(documents)
    results = tuple(r for i, r in enumerate(response.results) if i not in wrong)
    kept = tuple(d for i, d in enumerate(documents) if i not in wrong)
    return response.model_copy(update={"results": results}), kept
