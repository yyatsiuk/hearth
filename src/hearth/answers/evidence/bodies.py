"""Whose own page a result is, and which pages follow fresher ones (docs/DESIGN.md section 10).

Independent task runs on 2026-11-26 found `evidence` leading with a third-party, archived or
stale page while the publishing body's own current page was among the results: a sales-tax
guide above the state's Department of Revenue, a calculator site above CMS, an archived CDC
FAQ above the current page, a game played in September for "next home game".

The body's own page is decided from the result alone, never from a list of sites:
- the publisher matching that already marked named publishers (`named_publisher`): the
  question spells the site's domain or its name;
- a capitalised acronym of three to six letters in the question equal to the site's name
  (CMS, CDC, USPS), unless it is an acronym for a thing;
- the page's own site name, the last part of its title, written out in the question
  ("| Washington Department of Revenue"), when something other than the title agrees: the
  site's declared name (`og:site_name`), a government host, or a host that spells the name.
  A title is written by whoever owns the page: "Independent visitor guide | Weekend tickets"
  and "Independent visitor guide | Cobalt Transit" sign a third party's page with a topic and
  with a name, and the label `publisher's own page` is not given for them (2026-12-19). The
  signature alone is a hint that ranks the page for reading (`likely_own_body`).
A name counts only on an ordinary or country-code domain: `sales.tax` and `medicare.tools`
spell a word of the question and are
third parties. An archive host is never the live body's page.

A government site for a question about a figure or rule a government sets (a tax, rate, fee,
rule, schedule, holiday) is not known to be the body that publishes the asked figure: on
2026-11-26 "Seattle sales tax rate 2027" led with a state page on recreation sales-tax
requirements, above the pages holding the 2027 rates. It is marked a government page and
goes first only when its reading states an answer (evidence._order).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntEnum

from hearth.answers.evidence.official import body_acronyms, domain_named, named_publisher, publisher
from hearth.search.result_copies import page_key

# Ordinary domains for a body's own site; "test" is reserved for testing (RFC 6761) and
# never appears in live results, so synthetic publishers keep their names.
_ORDINARY = frozenset({"com", "org", "net", "edu", "gov", "mil", "int", "us", "test"})
_GOVERNMENT = re.compile(r"(?:^|\.)(?:(?:gov|mil)(?:\.[a-z]{2})?|(?:go|lg)\.jp)$")
_ARCHIVES = frozenset(
    {"web.archive.org", "archive.org", "archive.ph", "archive.today", "archive.is"}
)
# Figures and rules a government sets for itself (question words, not sites).
_OFFICIAL = re.compile(
    r"\b(?:tax(?:es)?|rates?|fees?|premiums?|deductibles?|rules?|regulations?|guidance"
    r"|guidelines?|recommend\w*|laws?|schedules?|holidays?|deadlines?|wages?|benefits?"
    r"|eligib\w*|requirements?|inspections?|permits?|limits?|isolat\w*|quarantine|VAT)\b|手数料",
    re.I,
)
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
# An event's own line gives its clock time ("September 20, 2026 - 1:25 pm").
_CLOCK = re.compile(r"\b\d{1,2}(?::\d{2})?\s*[ap]\.?m\b|\b\d{1,2}:\d{2}\b", re.I)
# A page opening with a date this long ago is past, whatever the line holds.
_PAST_DAYS = 14


def archived(url: str) -> bool:
    host = page_key(url)[0]
    return host in _ARCHIVES or host.endswith(".archive.org") or host.startswith("archive.")


def government(url: str) -> bool:
    return bool(_GOVERNMENT.search(page_key(url)[0]))


def own_body(url: str, title: str, question: str, *, site_name: str = "") -> bool:
    """Whether the result is a page on the site of the body the question names.

    `site_name`: the page's own declared name (`og:site_name`), known once it is read.
    """
    return _own_body(url, title, question, site_name=site_name, signed=False)


def likely_own_body(url: str, title: str, question: str) -> bool:
    """`own_body`, or a title signed with a name the question writes out: a hint that
    ranks a page for reading, never a reason to say whose page it is."""
    return _own_body(url, title, question, site_name="", signed=True)


def _own_body(url: str, title: str, question: str, *, site_name: str, signed: bool) -> bool:
    host, path, _ = page_key(url)
    domain = publisher(host)
    suffix = domain.rsplit(".", 1)[-1]
    if archived(url) or "." not in domain:
        return False
    if domain_named(host, domain, question):
        return True
    if suffix not in _ORDINARY and len(suffix) != 2:
        return False
    acronyms = body_acronyms(question)
    if named_publisher(url, question, acronyms=acronyms):
        return True
    if (site := _site_named(title, question)) and (signed or _site_agrees(host, site, site_name)):
        return True
    return _agency_or_store(host, path, domain, title, question, acronyms)


def _words(name: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", name.casefold()) if ch.isalnum())


def _site_agrees(host: str, site: str, site_name: str) -> bool:
    """Whether something other than the title says the title's signature is the site's.

    The page's own `og:site_name`; a government host (the body's pages carry its name); or
    the host's first label spelling the name or its initials ("cobalttransit", "mta").
    """
    name = _words(site)
    if site_name and _words(site_name) == name:
        return True
    if _GOVERNMENT.search(host):
        return True
    label = _words(host.removeprefix("www.").split(".", 1)[0])
    initials = "".join(word[0] for word in site.split() if word[:1].isalnum())
    return label == name or (len(label) >= 3 and label == initials.casefold())


def _agency_or_store(
    host: str,
    path: str,
    domain: str,
    title: str,
    question: str,
    acronyms: frozenset[str],
) -> bool:
    name = domain.split(".", 1)[0].upper()
    root = path.strip("/").split("/", 1)[0].upper()
    # A long agency domain may spell out the acronym used as its root directory.
    if name in acronyms or (root in acronyms and re.match(".*".join(root), name)):
        return True
    if host.startswith(("stores.", "locations.")):
        # Store locators sign the title with the chain's name even when the domain is
        # romanized. A review of the same branch has only the subject name (L14).
        brand = re.search(r"【([^【】]{2,40})】$", title)
        if brand and brand[1] in question and brand[1] in _SEPARATORS.split(title)[0]:
            return True
    # The agency can sit below a region in a government namespace (metro.sp.gov.br).
    agency = host.removeprefix("www.").split(".", 1)[0]
    if not _GOVERNMENT.search(host) or len(agency) < 4:
        return False
    plain = "".join(
        ch for ch in unicodedata.normalize("NFD", question) if not unicodedata.combining(ch)
    )
    return re.search(rf"\b{re.escape(agency)}\b", plain, re.I) is not None


def government_page(url: str, question: str) -> bool:
    """A live government page for a question about a figure or rule a government sets."""
    return not archived(url) and government(url) and government_question(question)


def government_question(question: str) -> bool:
    return bool(_OFFICIAL.search(question))


class ReadPriority(IntEnum):
    SECONDARY = 0
    GOVERNMENT = 1
    OWNER = 2


def read_priority(url: str, title: str, question: str) -> ReadPriority:
    """A named body's own page has a stronger claim than a government page about the topic.

    A title that is signed with the body's name ranks a page for reading (`likely_own_body`)."""
    if likely_own_body(url, title, question):
        return ReadPriority.OWNER
    if government_page(url, question):
        return ReadPriority.GOVERNMENT
    return ReadPriority.SECONDARY


def _site_named(title: str, question: str) -> str:
    """The title's last part as written, when the question writes it out; otherwise empty.

    It is the signature a site puts on its pages (two words or more: a one-word part is often
    a place, "| Washington"). The signature is only what the title says.
    """
    parts = _SEPARATORS.split(title)
    if len(parts) < 2:
        return ""
    signature = parts[-1].strip()
    site = re.sub(r"^the\s+", "", signature.casefold())
    if len(site.split()) < 2:
        return ""
    found = re.search(rf"(?<!\w){re.escape(site)}(?!\w)", question.casefold()) is not None
    return signature if found else ""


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


def past_opening(markdown: str, today: date) -> tuple[str, bool] | None:
    """The past date a page opens with, and whether that moves the page; None otherwise.

    The first full date in the page's opening that is not a publication or update stamp.
    It is an event's own date, and moves the page behind others, only when its line also
    gives a clock time ("September 20, 2026 - 1:25 pm") or it is two weeks or more before
    today: a news article opening with last week's dateline is often the best source for a
    "next" question.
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
            if when >= today:
                return None
            event = bool(_CLOCK.search(line)) or (today - when).days >= _PAST_DAYS
            return m[0], event
    return None


@dataclass(frozen=True, slots=True)
class Standing:
    """How a reply lists one result."""

    own: bool = False  # on the site of the body the question names
    government: bool = False  # a government page for a government figure, not named
    # Why it follows fresher pages: "archived", "past" (a past event) or "old" (its own
    # date over a year ago, for a current question); "" when it does not.
    later: str = ""
    marks: str = ""  # what its header line says about it


def standing(  # noqa: PLR0913 - the page's reading and its declared name beside the listing
    url: str,
    title: str,
    question: str,
    *,
    record: bool,
    page_date: str,
    markdown: str,
    today: date,
    site_name: str = "",
) -> Standing:
    """`record`: a publisher record the call added, already titled as the publisher's own;
    `site_name`: the page's own declared name, when it was read."""
    own = not record and own_body(url, title, question, site_name=site_name)
    official = not record and not own and government_page(url, question)
    copy = archived(url)
    old = asks_current(question, today) and stale(page_date, today)
    past = past_opening(markdown, today) if markdown and asks_next(question) else None
    marks = "".join(
        mark
        for mark, applies in (
            (" · publisher's own page", own),
            (" · government page", official),
            (" · archived copy", copy),
            (" · over a year old", old and not copy),
            (f" · opens with a past date ({past[0] if past else ''})", past is not None),
        )
        if applies
    )
    event = past is not None and past[1]
    later = "archived" if copy else "past" if event else "old" if old else ""
    return Standing(own, official, later, marks)


def fresher(kind: str, page_date: str, later: str) -> bool:
    """Whether a page with `page_date` and its own `later` goes before one that is `kind`.

    A live page goes before an archived copy and an upcoming one before a past event; a page
    goes before an old one only when its own date says it is fresher (an undated page is not
    known to be: a store's policy dated 2010 kept its place before an undated partner PDF of
    2021 in a panel replay, shopping-laptop-return).
    """
    return not later and (kind != "old" or bool(page_date))
