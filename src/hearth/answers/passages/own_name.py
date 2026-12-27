"""A question's words that only name the page it was asked of, taken out before its search.

"In the paper 'TITLE', which ..." and "On ADDRESS, which ..." say where to look. Searched as
words they lead to the pages with the title at their head or to sections that share words with
the address, past the passage that answers.
"""

import re

from hearth.answers.passages.literal import content_words
from hearth.models import Document
from hearth.text.urls import normalize_url

_URL = re.compile(r"https?://[^\s<>\"'`\u2018\u2019\u201c\u201d]+", re.I)
_KIND = (
    r"(?:(?:web\s*|blog\s*)?(?:page|site|post)|paper|article|report|document|documentation|docs|"
    r"guide|book|manual|study|thesis|preprint)"
)
_INTO = rf"(?:the|this)\s+(?:{_KIND}\s+)?|{_KIND}\s+"
_BEFORE_URL = re.compile(
    rf"(?:\b(?:read|open|visit|see|on|at|in|from|according\s+to)\s+(?:{_INTO})?(?:at\s+)?)?[<(\[]?$",
    re.I,
)
_SEPARATOR = re.compile(r"\s+(?:[|\u00b7\u2013\u2014-]|::)\s+")
_OPEN, _CLOSE = r"[\"'`*_\u2018\u201c\u00ab]*", r"[\"'`*_\u2019\u201d\u00bb]*"
# A shorter title ("Pricing", "Release 3.2") is as often the subject of the question.
_TITLE_WORDS = 3


def _page_of(url: str) -> str:
    """One spelling of an address; empty for one that also names a place on its page."""
    if "#" in url:
        return ""
    try:
        return normalize_url(url).partition("://")[2].removeprefix("www.").rstrip("/")
    except ValueError:
        return ""


def _without_address(question: str, own: frozenset[str]) -> str:
    kept, end = "", 0
    for found in _URL.finditer(question):
        url = found[0].rstrip(".,:;!?)]")
        if _page_of(url) not in own:
            continue
        before = question[end : found.start()]
        kept += before[: match.start()] if (match := _BEFORE_URL.search(before)) else before
        end = found.start() + len(url)
        # The marks that closed the address go with it; the question's own mark stays.
        end += len(question[end:]) - len(question[end:].lstrip(".,:;)]>"))
    rest = question[end:]
    if not kept.strip() or rest[:1] in {"?", "!"}:
        return (kept.rstrip() + rest).strip()
    return f"{kept.rstrip()} {rest.strip()}".strip()


def _names(title: str) -> list[str]:
    """The title and its parts between separators, one of which is often the site's name."""
    parts = dict.fromkeys((title, *_SEPARATOR.split(title)))
    words = [re.findall(r"\w+", part) for part in parts]
    patterns = [r"\W+".join(map(re.escape, w)) for w in words if len(w) >= _TITLE_WORDS]
    return sorted(patterns, key=len, reverse=True)


def _naming_once_less(question: str, title: str) -> str:
    for name in _names(title):
        quoted = rf"{_OPEN}{name}\W?{_CLOSE}"
        source = rf"(?:according\s+to|in|on|from|per|under)\s+(?:{_INTO})?(?:titled\s+)?{quoted}"
        for pattern in (rf"^(?:{source}\s*,|{quoted}\s*:)\s+", rf"\s+(?:{source}|\({quoted}\))$"):
            body = question.rstrip("?!. ")
            if found := re.search(pattern, body, re.I):
                mark = question[len(body) :].strip()
                return (body[: found.start()] + body[found.end() :]).strip() + mark
    return question


def _without_title(question: str, title: str) -> str:
    # "TITLE: in the paper 'TITLE', which ...": each naming goes, up to two.
    return _naming_once_less(_naming_once_less(question, title), title)


def own_question(question: str, title: str, addresses: tuple[str, ...]) -> str:
    """The question without the page's own address and title where they only say where to look."""
    own = frozenset(filter(None, map(_page_of, addresses)))
    for shorter in (_without_address(question, own), question):
        asked = _without_title(shorter, title)
        for trial in (asked, shorter):
            if content_words(trial):
                return trial
    return question


def asked_of(document: Document, question: str) -> str:
    return own_question(question, document.title or "", (document.url, document.final_url))
