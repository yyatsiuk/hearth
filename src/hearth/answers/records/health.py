"""The registries' own records for a plain question about trials or PubMed's literature.

docs/DESIGN.md section 10, Publisher records named by the question. On 2026-11-26
`evidence` answered a bare trial number with a different trial, trials near a city with
aggregator pages, and "the most recent randomized trials ... indexed in PubMed" with a
third-party page. ClinicalTrials.gov's and PubMed's records are read by
`engine/adapters/official_urls.py`.
"""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlencode

from hearth.answers.records.places import place
from hearth.answers.records.publisher_record import Record

_STUDIES = "https://clinicaltrials.gov/api/v2/studies?"
_ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
_NCT = re.compile(r"\bNCT\d{8}\b", re.I)
_RECRUITING = re.compile(
    r"\b(?:recruiting|enrolling|open to (?:new )?(?:patients|participants)"
    r"|accepting (?:new )?(?:patients|participants))\b",
    re.I,
)
_NEAR = r"(?:near|around|close to|in|within\s+\d{1,3}\s*(?:mi|miles|km)\s+of)"
_WHO = r"(?:(?:adults?|children|kids|patients|people|participants|women|men)\s+)?"
_CONDITION = (
    re.compile(
        r"\b(?:recruiting|enrolling)\s+" + _WHO + r"(?:with|who have|for)\s+(?P<c>.+?)\s+"
        + _NEAR + r"\s",
        re.I,
    ),
    re.compile(
        r"\b(?:trials?|studies)\s+(?:for|of|on|treating|testing)\s+(?P<c>.+?)\s+" + _NEAR + r"\s",
        re.I,
    ),
    re.compile(
        r"\b(?:recruiting|enrolling)\s+(?P<c>.+?)\s+(?:clinical\s+)?(?:trials?|studies)\s+"
        + _NEAR + r"\s",
        re.I,
    ),
)  # fmt: skip
_TRIM = re.compile(
    r"^(?:clinical\s+)?(?:trials?\s+)?(?:for\s+)?"
    r"|\s+(?:that\s+)?(?:are|is)\s+(?:currently\s+|now\s+)?(?:recruiting|enrolling)$"
    r"|\s+(?:patients|adults|children)$",
    re.I,
)
_DISTANCE = re.compile(r"\bwithin\s+(\d{1,3})\s*(mi|miles|km)\b", re.I)
# The registry's own age groups (aggFilters=ages:...), checked live on 2026-11-26.
_AGES = (
    (re.compile(r"\b(?:older adults|seniors|aged 65|65 and (?:over|older))\b", re.I), "older"),
    (re.compile(r"\b(?:children|kids|pediatric|paediatric)\b", re.I), "child"),
    (re.compile(r"\badults?\b", re.I), "adult"),
)
_PUBMED = re.compile(r"\bpubmed\b|\bmedline\b", re.I)
_TYPES = (
    (re.compile(r"\brandomi[sz]ed (?:controlled )?(?:clinical )?trials?\b|\bRCTs?\b", re.I),
     "randomized controlled trial"),
    (re.compile(r"\bmeta-?analys[ie]s\b", re.I), "meta-analysis"),
    (re.compile(r"\bsystematic reviews?\b", re.I), "systematic review"),
    (re.compile(r"\bclinical trials?\b", re.I), "clinical trial"),
)  # fmt: skip
_LITERATURE = (
    r"(?:trials?|RCTs?|studies|papers|articles|reviews|meta-?analys[ie]s|publications|research)"
)
_TOPIC = re.compile(
    _LITERATURE + r"\s+(?:of|on|about|for|evaluating|testing|into)\s+(?P<t>.+?)"
    r"(?=\s+(?:indexed|listed|published|in pubmed|on pubmed|from pubmed|since|from|after)\b"
    r"|[?:;,.]|$)",
    re.I,
)
_COUNT = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10}
_FILLER = re.compile(r"\b(?:the|a|an|patients?|people|adults?|humans?)\b", re.I)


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
    condition = _TRIM.sub("", condition).strip(" ,")
    if not condition or len(condition.split()) > 8 or re.search(r"[?;]", condition):
        return ()
    miles = _miles(question)
    query = {
        "query.cond": condition,
        "filter.overallStatus": "RECRUITING",
        "filter.geo": f"distance({where.lat},{where.lon},{miles}mi)",
    }
    who = next((ages for pattern, ages in _AGES if pattern.search(question)), "")
    query |= {"aggFilters": f"ages:{who}"} if who else {}
    query |= {"countTotal": "true", "pageSize": "10"}
    group = {"adult": ", adults", "child": ", children", "older": ", older adults"}.get(who, "")
    return (
        Record(
            _STUDIES + urlencode(query),
            f"ClinicalTrials.gov's own list of recruiting trials · {condition}{group} "
            f"within {miles} mi of {where.label}",
        ),
    )


def _miles(question: str) -> int:
    if match := _DISTANCE.search(question):
        value = int(match[1])
        return max(1, round(value / 1.609)) if match[2].lower() == "km" else value
    return 50


def pubmed(question: str, _today: date) -> tuple[Record, ...]:
    """PubMed's own search for literature a question asks of PubMed by name: the topic's
    words in titles, the asked publication type, newest first when asked for the latest."""
    if not _PUBMED.search(question) or (topic := _TOPIC.search(question)) is None:
        return ()
    concepts = [
        " ".join(_FILLER.sub(" ", part).split())
        for part in re.split(r"\s+(?:in|and|for|with|among|versus|vs\.?|on)\s+", topic["t"])
    ]
    concepts = [c for c in concepts if c and re.fullmatch(r"[\w -]{2,60}", c)]
    if not concepts or len(concepts) > 4:
        return ()
    terms = [f'"{c}"[ti]' if " " in c else f"{c}[ti]" for c in concepts]
    kind = next((name for pattern, name in _TYPES if pattern.search(question)), "")
    terms += [f'"{kind}"[pt]'] if kind else []
    if since := re.search(r"\b(?:since|from|after)\s+((?:19|20)\d\d)\b", question, re.I):
        terms.append(f"{since[1]}:3000[dp]")
    recent = re.search(r"\b(?:most recent|latest|newest|recent)\b", question, re.I)
    count = re.search(r"\b(\d{1,2}|" + "|".join(_COUNT) + r")\s+(?:most recent|latest|newest)\b",
                      question, re.I)  # fmt: skip
    size = count[1].casefold() if count else "5"
    query = {"db": "pubmed", "term": " AND ".join(terms), "retmode": "json"}
    query |= {"sort": "pub_date"} if recent else {}
    query |= {"retmax": str(min(10, int(_COUNT.get(size, size)))), "tool": "hearth"}
    order = "newest first" if recent else "PubMed's order"
    return (
        Record(
            _ESEARCH + urlencode(query),
            f"PubMed's own search · {' AND '.join(terms)} · {order}",
        ),
    )
