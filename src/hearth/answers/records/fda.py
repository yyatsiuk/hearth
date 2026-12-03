"""openFDA's own records for a plain question about a drug label, a shortage or recalls.

docs/DESIGN.md section 10, Publisher records named by the question. On 2026-11-26 `evidence`
ranked 2012 and 2016 label PDFs first for current labels, a third-party mirror first for a
shortage, and listed every drug's recalls for "blood pressure medicines". The drugs come
from `records_drugs.drugs`, which names a drug only where the wording places one;
`engine/adapters/public_records.py` reads the records.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

from hearth.answers.records.drugs import Drug, drugs
from hearth.answers.records.publisher_record import Record

FDA = "https://api.fda.gov/drug/"
LABEL_TITLE = "openFDA's own current label, the maker's newest by effective date · "
_LABEL = re.compile(
    r"\b(?:FDA|drug)\s+labels?|prescribing information|package insert|boxed warnings?"
    r"|black[- ]box warnings?|medication guide",
    re.I,
)
_SHORTAGE = re.compile(r"\bshortages?\b", re.I)
_RECALL = re.compile(r"\brecall(?:s|ed)?\b", re.I)
_FDA_WORDS = re.compile(r"\bFDA\b|\bdrugs?\b|\bmedications?\b|\bmedicines?\b", re.I)
_OTHER_RECALLS = re.compile(
    r"\b(?:cpsc|nhtsa|vehicles?|cars?|trucks?|strollers?|toys?|food|foods|devices?|usda)\b", re.I
)
_WINDOW = re.compile(
    r"\b(?:last|past|previous)\s+(?:(?P<n>\d{1,3})\s+)?(?P<unit>days?|weeks?|months?|years?)\b",
    re.I,
)
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}
# A class of drugs named in place of drugs: "for blood pressure medicines".
_CLASS = re.compile(
    r"\b(?:for|of|involving)\s+((?:[a-z-]+\s+){0,3}(?:medicines|medications|drugs|pills))\b",
    re.I,
)


def _either(field: str, names: tuple[str, ...], *more: str) -> str:
    terms = [f'{f}:"{name.casefold()}"' for name in names for f in (field, *more)]
    return "(" + " ".join(terms) + ")"


def labels(question: str, _today: date) -> tuple[Record, ...]:
    """The current label of each drug a label question names: the original packager's (the
    maker's) newest by effective date, under its generic or its brand name.
    A repackager relabels the same text later: on 2026-11-26 the newest apixaban label in
    openFDA was a repackager's (Aphena)."""
    if not _LABEL.search(question):
        return ()
    return tuple(_label(drug) for drug in drugs(question))


def _label(drug: Drug) -> Record:
    # Either name: openFDA had no original packager's label under the brand "lexapro" while
    # escitalopram's makers had current ones (2026-11-26).
    term = _either("openfda.generic_name", drug.names, "openfda.brand_name")
    query = {
        "search": f"{term} AND openfda.is_original_packager:true",
        "sort": "effective_time:desc",
        "limit": "1",
    }
    shown = f"{drug.brand} ({drug.name})" if drug.brand and drug.name else drug.brand or drug.name
    return Record(FDA + "label.json?" + urlencode(query), LABEL_TITLE + shown)


def shortages(question: str, _today: date) -> tuple[Record, ...]:
    """FDA's drug shortage reports for each drug a shortage question names."""
    if not _SHORTAGE.search(question) or not _FDA_WORDS.search(question):
        return ()
    out = []
    for drug in drugs(question):
        term = _either("generic_name", drug.names, "openfda.generic_name", "openfda.brand_name")
        query = {"search": term, "sort": "update_date:desc", "limit": "10"}
        out.append(
            Record(
                FDA + "shortages.json?" + urlencode(query),
                f"openFDA's own drug shortage reports · {' / '.join(drug.names)}",
            )
        )
    return tuple(out)


def recalls(question: str, today: date) -> tuple[Record, ...]:
    """FDA drug recalls reported within the asked window, newest first: of the drugs the
    question names, or of all drugs, said in the title, when it names only a class."""
    if not _RECALL.search(question) or _OTHER_RECALLS.search(question):
        return ()
    if not _FDA_WORDS.search(question) or (window := _WINDOW.search(question)) is None:
        return ()
    days = int(window["n"] or 1) * _UNIT_DAYS[window["unit"].casefold().rstrip("s")]
    start = today - timedelta(days=min(days, 3650))
    search = f"report_date:[{start:%Y%m%d} TO {today:%Y%m%d}]"
    named = [name for drug in drugs(question) for name in drug.names]
    if named:
        search += " AND " + _either("product_description", tuple(named), "openfda.generic_name")
        what = ", ".join(named)
    elif kind := _CLASS.search(question):
        # openFDA has no field for "blood pressure medicines": the window's reports are all
        # listed and the title says so (health run, 2026-11-26, task H2).
        what = f"all drugs, not filtered to {kind[1].casefold()}"
    else:
        what = "all drugs"
    query = {"search": search, "sort": "report_date:desc", "limit": "20"}
    return (
        Record(
            FDA + "enforcement.json?" + urlencode(query),
            f"openFDA's own drug recall reports · {what} · reported {start} to {today}",
        ),
    )
