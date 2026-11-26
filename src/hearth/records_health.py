"""The registries' own records for a plain question about a trial, a drug label or recalls.

docs/DESIGN.md section 10, Publisher records. On 2026-11-26 `evidence` answered a bare
trial number with a different trial, a trials-near-a-city question with aggregator pages,
and a current drug label with 2016 and 2017 label PDFs; the registries' own interfaces
answered each in one read. ClinicalTrials.gov's records are read by
`engine/adapters/official_urls.py`, openFDA's by `engine/adapters/public_records.py`.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

from hearth.publisher_record import Record
from hearth.record_places import place

_STUDIES = "https://clinicaltrials.gov/api/v2/studies?"
_FDA = "https://api.fda.gov/drug/"
_NCT = re.compile(r"\bNCT\d{8}\b", re.I)
_RECRUITING = re.compile(
    r"\b(?:recruiting|enrolling|open to (?:new )?(?:patients|participants)"
    r"|accepting (?:new )?(?:patients|participants))\b",
    re.I,
)
_NEAR = r"(?:near|around|close to|in|within\s+\d{1,3}\s*(?:mi|miles|km)\s+of)"
_CONDITION = (
    re.compile(
        r"\b(?:trials?|studies)\s+(?:for|of|on|treating|testing)\s+(?P<c>.+?)\s+" + _NEAR + r"\s",
        re.I,
    ),
    re.compile(
        r"\b(?:recruiting|enrolling)\s+(?P<c>.+?)\s+(?:clinical\s+)?(?:trials?|studies)\s+"
        + _NEAR
        + r"\s",
        re.I,
    ),
)
_DISTANCE = re.compile(r"\bwithin\s+(\d{1,3})\s*(mi|miles|km)\b", re.I)
_LABEL_WORDS = (
    r"(?:FDA\s+|drug\s+|current\s+|official\s+)*(?:label(?:ing)?|prescribing information"
    r"|package insert|boxed warning|black[- ]box warning|medication guide)\b"
)
_LABEL = re.compile(
    r"\b(?:FDA|drug)\s+label|prescribing information|package insert|boxed warning"
    r"|black[- ]box warning|medication guide",
    re.I,
)
_DRUG = (
    re.compile(_LABEL_WORDS + r"\s+(?:for|of|on)\s+(?P<d>[A-Za-z][\w-]{2,})\b", re.I),
    re.compile(r"\b(?P<d>[A-Za-z][\w-]{2,})(?:['\u2019]s)?\s+" + _LABEL_WORDS, re.I),
)
_NOT_DRUGS = frozenset(
    [
        "the",
        "its",
        "this",
        "that",
        "current",
        "latest",
        "official",
        "fda",
        "drug",
        "what",
        "does",
        "which",
        "generic",
        "brand",
        "new",
        "a",
        "an",
        "us",
        "u.s.",
        "for",
        "of",
        "on",
        "is",
        "are",
        "about",
    ]
)
_RECALL = re.compile(r"\brecall(?:s|ed)?\b", re.I)
_OTHER_RECALLS = re.compile(
    r"\b(?:cpsc|nhtsa|vehicles?|cars?|trucks?|strollers?|toys?|food|foods|devices?|usda)\b", re.I
)
_RECALL_SUBJECT = (
    re.compile(r"\brecalls?\s+(?:of|for|involving)\s+(?P<s>[A-Za-z][\w-]{2,})\b", re.I),
    re.compile(r"\b(?P<s>[A-Za-z][\w-]{2,})\s+(?:drug\s+)?recalls?\b", re.I),
)
_WINDOW = re.compile(
    r"\b(?:last|past|previous)\s+(?:(?P<n>\d{1,3})\s+)?(?P<unit>days?|weeks?|months?|years?)\b",
    re.I,
)
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}


def trials(question: str, _today: date) -> tuple[Record, ...]:
    """A trial number names its study record; recruiting trials for a condition near a US
    place name the registry's own search by distance from that place."""
    numbers = list(dict.fromkeys(m.upper() for m in _NCT.findall(question)))
    if numbers:
        return tuple(
            Record(
                f"https://clinicaltrials.gov/study/{n}", f"ClinicalTrials.gov's own record · {n}"
            )
            for n in numbers[:3]
        )
    if not _RECRUITING.search(question) or (where := place(question)) is None:
        return ()
    condition = next((m["c"] for p in _CONDITION if (m := p.search(question))), "")
    condition = re.sub(
        r"^(?:clinical\s+)?(?:trials?\s+)?(?:for\s+)?"
        r"|\s+(?:that\s+)?(?:are|is)\s+(?:currently\s+|now\s+)?(?:recruiting|enrolling)$"
        r"|\s+patients$",
        "",
        condition,
    )
    condition = condition.strip(" ,")
    if not condition or len(condition.split()) > 8 or re.search(r"[?;]", condition):
        return ()
    miles = _miles(question)
    query = {
        "query.cond": condition,
        "filter.overallStatus": "RECRUITING",
        "filter.geo": f"distance({where.lat},{where.lon},{miles}mi)",
        "countTotal": "true",
        "pageSize": "10",
    }
    return (
        Record(
            _STUDIES + urlencode(query),
            f"ClinicalTrials.gov's own list of recruiting trials · {condition} "
            f"within {miles} mi of {where.label}",
        ),
    )


def _miles(question: str) -> int:
    if match := _DISTANCE.search(question):
        value = int(match[1])
        return max(1, round(value / 1.609)) if match[2].lower() == "km" else value
    return 50


def labels(question: str, _today: date) -> tuple[Record, ...]:
    """The current label of the drug a label question names: the original packager's (the
    maker's) newest by effective date. A repackager relabels the same text later, and on
    2026-11-26 the newest apixaban label in openFDA was a repackager's (Aphena)."""
    if not _LABEL.search(question) and not (
        re.search(r"\blabel", question, re.I) and re.search(r"\bFDA\b", question)
    ):
        return ()
    drug = _drug(question)
    if drug is None:
        return ()
    term = f'(openfda.generic_name:"{drug}" openfda.brand_name:"{drug}")'
    query = {
        "search": f"{term} AND openfda.is_original_packager:true",
        "sort": "effective_time:desc",
        "limit": "1",
    }
    return (
        Record(
            _FDA + "label.json?" + urlencode(query),
            f"openFDA's own current label, the maker's newest by effective date · {drug}",
        ),
    )


def _drug(question: str) -> str | None:
    for pattern in _DRUG:
        for match in pattern.finditer(question):
            word = match["d"].casefold()
            if word not in _NOT_DRUGS and not word.isdigit():
                return word
    return None


def recalls(question: str, today: date) -> tuple[Record, ...]:
    """FDA drug recalls reported within the asked window, newest first."""
    if not _RECALL.search(question) or _OTHER_RECALLS.search(question):
        return ()
    if not re.search(r"\bFDA\b|\bdrugs?\b|\bmedications?\b", question, re.I):
        return ()
    window = _WINDOW.search(question)
    if window is None:
        return ()
    days = int(window["n"] or 1) * _UNIT_DAYS[window["unit"].casefold().rstrip("s")]
    start = today - timedelta(days=min(days, 3650))
    subject = next(
        (
            word
            for p in _RECALL_SUBJECT
            for m in p.finditer(question)
            if (word := m["s"].casefold()) not in _NOT_DRUGS | {"drug", "fda", "recent"}
        ),
        None,
    )
    search = f"report_date:[{start:%Y%m%d} TO {today:%Y%m%d}]"
    if subject:
        search += f' AND (product_description:"{subject}" openfda.generic_name:"{subject}")'
    query = {"search": search, "sort": "report_date:desc", "limit": "20"}
    what = subject or "all drugs"
    return (
        Record(
            _FDA + "enforcement.json?" + urlencode(query),
            f"openFDA's own drug recall reports · {what} · reported {start} to {today}",
        ),
    )
