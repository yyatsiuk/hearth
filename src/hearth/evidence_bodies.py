"""Whose own page a result is, and which pages follow fresher ones (docs/DESIGN.md section 10).

Independent task runs on 2026-11-26 found `evidence` leading with a third-party, archived or
stale page while the publishing body's own current page was among the results: a sales-tax
guide above the state's Department of Revenue, a calculator site above CMS, an archived CDC
FAQ above the current page, a game played in September for "next home game".

The body's own page is decided from the result alone, never from a list of sites:
- the publisher matching that already marked named publishers (`named_publisher`): the
  question spells the site's domain or its name;
- a capitalised acronym in the question equal to the site's name (CMS, CDC, USPS, NYC);
- the page's own site name, the last part of its title, written out in the question
  ("| Washington Department of Revenue");
- a government site for a question about a figure or rule a government sets (a tax, rate,
  fee, premium, rule, guidance, schedule or holiday).
A name counts only on an ordinary domain (.com, .org, .net, .edu, .gov, .mil, .int, .us or a
government suffix): `sales.tax` and `medicare.tools` spell a word of the question and are
third parties. An archive host is never the live body's page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from hearth.evidence_official import named_publisher, publisher
from hearth.result_copies import page_key

# Ordinary domains for a body's own site; "test" is reserved for testing (RFC 6761) and
# never appears in live results, so synthetic publishers keep their names.
_ORDINARY = frozenset({"com", "org", "net", "edu", "gov", "mil", "int", "us", "test"})
_GOVERNMENT = re.compile(r"(?:^|\.)(?:gov|mil)(?:\.[a-z]{2})?$")
_ARCHIVES = frozenset(
    {"web.archive.org", "archive.org", "archive.ph", "archive.today", "archive.is"}
)
# Figures and rules a government sets for itself (question words, not sites).
_OFFICIAL = re.compile(
    r"\b(?:tax(?:es)?|rates?|fees?|premiums?|deductibles?|rules?|regulations?|guidance"
    r"|guidelines?|recommend\w*|laws?|schedules?|holidays?|deadlines?|wages?|benefits?"
    r"|eligib\w*|requirements?|inspections?|permits?|limits?|isolat\w*|quarantine)\b",
    re.I,
)
_ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
_SEPARATORS = re.compile(r"\s+[|\u2013\u2014-]\s+")
_CURRENT = re.compile(
    r"\b(?:current(?:ly)?|latest|today|tonight|right now|now|next|upcoming|this year)\b", re.I
)
_NEXT = re.compile(r"\b(?:next|upcoming)\b", re.I)
_PERIOD = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?")
_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_FULL_DATE = re.compile(
    r"\b(" + "|".join(_MONTHS) + r"|" + "|".join(m[:3] for m in _MONTHS) + r")\.?\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b",
    re.I,
)
_STAMP = re.compile(r"\b(?:updated|published|posted|modified|reviewed|as of|copyright)\b", re.I)


def archived(url: str) -> bool:
    host = page_key(url)[0]
    return host in _ARCHIVES or host.endswith(".archive.org") or host.startswith("archive.")


def government(url: str) -> bool:
    return bool(_GOVERNMENT.search(page_key(url)[0]))


def own_body(url: str, title: str, question: str) -> bool:
    """Whether the result is a page on the site of the body the question names or concerns."""
    if archived(url):
        return False
    domain = publisher(page_key(url)[0])
    if "." not in domain:
        return False
    if domain.rsplit(".", 1)[-1] not in _ORDINARY and not government(url):
        return False
    name = domain.split(".", 1)[0].upper()
    if named_publisher(url, question) or name in _ACRONYM.findall(question):
        return True
    if _site_named(title, question):
        return True
    return government(url) and bool(_OFFICIAL.search(question))


def _site_named(title: str, question: str) -> bool:
    """The title's last part, the site's own name, written out in the question (two words
    or more: a one-word part is often a place, "| Washington")."""
    parts = _SEPARATORS.split(title)
    if len(parts) < 2:
        return False
    site = re.sub(r"^the\s+", "", parts[-1].strip().casefold())
    if len(site.split()) < 2:
        return False
    return re.search(rf"(?<!\w){re.escape(site)}(?!\w)", question.casefold()) is not None


def asks_current(question: str, today: date) -> bool:
    """Current, latest, today, next, or this year named."""
    return bool(_CURRENT.search(question)) or str(today.year) in question


def asks_next(question: str) -> bool:
    return bool(_NEXT.search(question))


def stale(page_date: str, today: date) -> bool:
    """A page whose own date (its whole period, a year or a month) ended over a year ago."""
    m = _PERIOD.match(page_date or "")
    if not m:
        return False
    year, month, day = int(m[1]), int(m[2] or 12), int(m[3] or 0)
    try:
        end = date(year, month, day) if day else _month_end(year, month)
    except ValueError:
        return False
    return end < today - timedelta(days=365)


def _month_end(year: int, month: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    return following - timedelta(days=1)


def past_event(markdown: str, today: date) -> str | None:
    """The event date a page opens with, when it is before today; None otherwise.

    The first full date in the page's opening that is not a publication or update stamp:
    an event page opens with its own date ("September 20, 2026 - 1:25 pm").
    """
    for line in markdown[:800].splitlines():
        if _STAMP.search(line):
            continue
        if m := _FULL_DATE.search(line):
            month = next(
                i for i, name in enumerate(_MONTHS, 1) if name.startswith(m[1][:3].lower())
            )
            try:
                when = date(int(m[3]), month, int(m[2]))
            except ValueError:
                return None
            return m[0] if when < today else None
    return None


@dataclass(frozen=True, slots=True)
class Standing:
    """How a reply lists one result."""

    own: bool = False  # on the site of the body the question names or concerns
    # Why it follows fresher pages: "archived", "past" (a past event) or "old" (its own
    # date over a year ago, for a current question); "" when it does not.
    later: str = ""
    marks: str = ""  # what its header line says about it


def standing(
    url: str,
    title: str,
    question: str,
    *,
    record: bool,
    page_date: str,
    markdown: str,
    today: date,
) -> Standing:
    """`record`: a publisher record the call added, already titled as the publisher's own."""
    own = not record and own_body(url, title, question)
    copy = archived(url)
    old = asks_current(question, today) and stale(page_date, today)
    past = past_event(markdown, today) if markdown and asks_next(question) else None
    marks = "".join(
        mark
        for mark, applies in (
            (" · publisher's own page", own),
            (" · archived copy", copy),
            (" · over a year old", old and not copy),
            (f" · past event ({past})", past is not None),
        )
        if applies
    )
    later = "archived" if copy else "past" if past is not None else "old" if old else ""
    return Standing(own, later, marks)


def fresher(kind: str, page_date: str, later: str) -> bool:
    """Whether a page with `page_date` and its own `later` goes before one that is `kind`.

    A live page goes before an archived copy and an upcoming one before a past event; a page
    goes before an old one only when its own date says it is fresher (an undated page is not
    known to be: a store's policy dated 2010 kept its place before an undated partner PDF of
    2021 in a panel replay, shopping-laptop-return).
    """
    return not later and (kind != "old" or bool(page_date))
