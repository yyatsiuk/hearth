"""The government's own records for a plain civic question: Federal Register documents, the
Supreme Court's slip opinions, the Labor Department's state minimum wages, USCIS fees.

docs/DESIGN.md section 10, Publisher records named by the question. On 2026-11-26 no civic
question got a `[Primary source]` line: a 14-day Federal Register question returned an August
document, USCIS fees came from a 2024 alert page, and the Court's own table rows were skipped
(civic runs). The Register's search is read by `engine/adapters/public_records.py`; the
others are read as pages and the fee schedule as its PDF.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

from hearth.answers.records.places import states
from hearth.answers.records.publisher_record import Record

_REGISTER = "https://www.federalregister.gov/api/v1/documents.json?"
# The Register's agency names as its search takes them (`conditions[agencies][]`).
_AGENCIES = {
    r"Department of Homeland Security|Homeland Security|DHS": "homeland-security-department",
    r"U\.?S\.? Citizenship and Immigration Services|USCIS": (
        "u-s-citizenship-and-immigration-services"
    ),
    r"Environmental Protection Agency|EPA": "environmental-protection-agency",
    r"Department of Labor|Labor Department|DOL": "labor-department",
    r"Food and Drug Administration|FDA": "food-and-drug-administration",
    r"Federal Trade Commission|FTC": "federal-trade-commission",
    r"Federal Communications Commission|FCC": "federal-communications-commission",
    r"Securities and Exchange Commission|SEC": "securities-and-exchange-commission",
    r"Internal Revenue Service|IRS": "internal-revenue-service",
    r"Department of (?:the )?Treasury|Treasury Department": "treasury-department",
    r"Department of Transportation|DOT": "transportation-department",
    r"Department of Education|Education Department": "education-department",
    r"Department of Energy|Energy Department": "energy-department",
    r"Department of State|State Department": "state-department",
    r"Department of Justice|Justice Department|DOJ": "justice-department",
    r"Department of Agriculture|USDA": "agriculture-department",
    r"Department of Commerce|Commerce Department": "commerce-department",
    r"Department of Health and Human Services|HHS": "health-and-human-services-department",
}
_TYPES = {r"proposed rules?": "PRORULE", r"final rules?|rules?": "RULE", r"notices?": "NOTICE"}
_TERM = re.compile(
    r"\b(?:about|on|concerning|regarding|mentioning|related to)\s+(?P<t>.+?)"
    r"(?=\s+(?:published|issued|in the|in|from|since|during|over|this|last|past)\b|[?,.;:]|$)",
    re.I,
)
_WINDOW = re.compile(
    r"\b(?:last|past|previous)\s+(?P<n>\d{1,3})\s+(?P<unit>days?|weeks?|months?)\b"
    r"|\bthis (?P<this>year|month)\b|\bsince (?P<since>\d{4}-\d{2}-\d{2})\b",
    re.I,
)
_FORM = re.compile(r"\b(?:Form\s+)?([IGN]-\d{3}[A-Z]?)\b")


def _window(question: str, today: date) -> tuple[date, str] | None:
    match = _WINDOW.search(question)
    if match is None:
        return None
    if match["since"]:
        start = date.fromisoformat(match["since"])
    elif match["this"]:
        start = today.replace(month=1, day=1) if match["this"] == "year" else today.replace(day=1)
    else:
        unit = match["unit"].casefold().rstrip("s")
        start = today - timedelta(days=int(match["n"]) * {"day": 1, "week": 7, "month": 30}[unit])
    return start, f"published {start} to {today}"


def _term(text: str) -> str:
    """The Register's search: `|` for OR, quotes around a hyphenated word or a phrase; an
    "OR" sent as a word is searched as the word (civic re-run, a silent zero)."""
    parts = re.split(r"\s+(?:OR|or)\s+|\s*\|\s*", text.strip(" \"'"))
    quoted = [f'"{p}"' if re.search(r"[-\s]", p) else p for p in (q.strip(" \"'") for q in parts)]
    return " | ".join(q for q in quoted if q.strip('"'))


def register(question: str, today: date) -> tuple[Record, ...]:
    """The Register's own search for an agency's documents about a term in a stated window."""
    if not re.search(r"\bFederal Register\b", question, re.I):
        return ()
    if not re.search(r"\b(?:documents?|rules?|notices?|published)\b", question, re.I):
        return ()
    agency = next((s for p, s in _AGENCIES.items() if re.search(rf"\b(?:{p})\b", question)), None)
    window = _window(question, today)
    term = _TERM.search(question)
    if agency is None or window is None or term is None or len(term["t"]) > 80:
        return ()
    start, span = window
    query = {
        "conditions[agencies][]": agency,
        "conditions[term]": _term(term["t"]),
        "conditions[publication_date][gte]": start.isoformat(),
        "conditions[publication_date][lte]": today.isoformat(),
    }
    if kind := next(
        (t for p, t in _TYPES.items() if re.search(rf"\b(?:{p})\b", question, re.I)), ""
    ):
        query["conditions[type][]"] = kind
    query |= {"order": "newest", "per_page": "20"}
    return (
        Record(
            _REGISTER + urlencode(query),
            f"Federal Register's own search · {agency} · {query['conditions[term]']} · {span}",
        ),
    )


def scotus(question: str, today: date) -> tuple[Record, ...]:
    """The Court's own slip-opinion table for the current term."""
    if not re.search(r"\bSupreme Court\b", question, re.I) or not re.search(
        r"\bopinions?\b", question, re.I
    ):
        return ()
    if not re.search(r"\b(?:this|current) term\b|\bso far\b|\bterm so far\b|\bOT\s?20\d\d\b"
                     r"|\blatest\b|\brecent\b", question, re.I):  # fmt: skip
        return ()
    year = today.year if today.month >= 10 else today.year - 1
    url = f"https://www.supremecourt.gov/opinions/slipopinion/{year % 100:02d}"
    return (Record(url, f"Supreme Court's own slip opinions · October Term {year}"),)


def minimum_wage(question: str, _today: date) -> tuple[Record, ...]:
    """The Labor Department's state table for each state's current minimum wage."""
    if not re.search(r"\bminimum wages?\b", question, re.I):
        return ()
    # A city's rate, or one announced for a later year, is not in the current state table.
    if re.search(r"\bcity of\b|\bcounty\b|\bannounce|\bwill (?:rise|increase)\b|\b2027\b"
                 r"|\bnext year\b|\bfederal\b(?!.*\bstate)", question, re.I):  # fmt: skip
        return ()
    codes = states(question)
    if not codes:
        return ()
    url = "https://www.dol.gov/agencies/whd/minimum-wage/state"
    return (
        Record(url, f"Department of Labor's own state minimum wage table · {', '.join(codes)}"),
    )


def uscis_fees(question: str, _today: date) -> tuple[Record, ...]:
    """USCIS's own fee schedule (Form G-1055) for the forms a fee question names."""
    if not re.search(r"\bfees?\b", question, re.I) or not re.search(
        r"\bUSCIS\b|\bG-1055\b|\bfiling\b", question, re.I
    ):
        return ()
    forms = [f for f in dict.fromkeys(_FORM.findall(question)) if f != "G-1055"]
    if not forms:
        return ()
    url = "https://www.uscis.gov/sites/default/files/document/forms/g-1055.pdf"
    return (Record(url, f"USCIS's own fee schedule (Form G-1055) · {', '.join(forms[:4])}"),)
