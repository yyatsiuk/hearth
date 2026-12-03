"""A job site's own card can point straight to the employer's posting."""

import re
from collections.abc import Iterator
from itertools import chain
from urllib.parse import unquote, urlsplit

from lxml import etree

from hearth.offers.cars.contracts import _public_url
from hearth.offers.jobs.contracts import Job, Posting
from hearth.offers.jobs.text import employer_key, slug

_BOARDS = {
    "boards.greenhouse.io": r"/([^/]+)/jobs/\d+",
    "job-boards.greenhouse.io": r"/([^/]+)/jobs/\d+",
    "jobs.ashbyhq.com": r"/([^/]+)/[\w-]+",
    "jobs.lever.co": r"/([^/]+)/[\w-]+",
    "jobs.smartrecruiters.com": r"/([^/]+)/\d+[\w-]*",
}
_JOB_PATH = re.compile(r"/(?:jobs?|positions?|postings?|requisitions?|openings?)/[^/]+", re.I)
_NON_POSTING = re.compile(r"(?:^|/)(?:apply|application|login|search|results|list)(?:/|$)", re.I)


_LABEL = re.compile(
    r"(?:view (?:the )?(?:original |employer.s )?(?:job|posting|job posting)|"
    r"apply(?: now| here| on (?:the )?(?:company|employer)(?:.s)? (?:website|site))?)",
    re.I,
)
_MD_LINK = re.compile(r"\[([^\[\]\n]+)\]\((https://[^\s)]+)\)")


def _named_links(description: object) -> Iterator[str]:
    if not isinstance(description, str):
        return
    text = description[:40_000]
    if "<a " in text.lower():
        # Parse only the card's own HTML snippet. Job descriptions also link to unrelated roles.
        root = etree.HTML(text.encode("utf-8", errors="replace"))
        if root is not None:
            for node in root.iter("a"):
                if (href := node.get("href")) and _LABEL.fullmatch(
                    " ".join(node.itertext()).strip()
                ):
                    yield href
    else:
        for label, url in _MD_LINK.findall(text):
            if _LABEL.fullmatch(label):
                yield url


def employer_posting(
    employer: str | None, *addresses: object, description: object = None
) -> str | None:
    """Keep only a named public job detail on the matching employer's host or board."""
    company = slug(employer_key(employer))
    if not company:
        return None
    for address in chain(addresses, _named_links(description)):
        if not isinstance(address, str) or not address.startswith("https://"):
            continue
        try:
            url = _public_url(address)
        except ValueError:
            continue
        parts = urlsplit(url)
        host = parts.hostname or ""
        path = unquote(parts.path).rstrip("/")
        if _NON_POSTING.search(path):
            continue
        if pattern := _BOARDS.get(host):
            board = re.fullmatch(pattern, path)
            if board and slug(board[1]) == company:
                return url
        elif _JOB_PATH.search(path) and re.fullmatch(
            rf"(?:(?:careers|jobs|www)\.)?{re.escape(company)}\.[a-z]+", host
        ):
            return url
    return None


def links(job: Job) -> Iterator[tuple[str, str, Posting]]:
    """Link order, retaining which card named an employer link the reader did not visit."""
    if not job.postings[0].own:
        named = {p.employer_url: p for p in job.postings if p.employer_url}
        if len(named) == 1:
            url, listing = next(iter(named.items()))
            yield "employer", url, listing
    for posting in job.postings:
        yield posting.source, posting.url, posting
